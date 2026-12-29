"""A pretend ST-Link: a pyOCD probe whose SWD side is an emulated chip in QEMU.

pyOCD's own code runs unchanged on top: it reads the debug port and ROM table, finds the core, and
halts it through DHCSR, just as it does with a real probe. Only the USB layer is missing.
"""
import struct

from pyocd.probe.debug_probe import DebugProbe

DHCSR, DCRSR, DCRDR, DEMCR = 0xE000EDF0, 0xE000EDF4, 0xE000EDF8, 0xE000EDFC
ROM = 0xE00FF000
REGSEL = {**{i: f"r{i}" for i in range(13)}, 13: "sp", 14: "lr", 15: "pc", 16: "xpsr", 17: "msp", 18: "psp"}


class FakeProbe(DebugProbe):
    def __init__(self, target):
        super().__init__()
        self.t = target
        self.ap = {0x00: 0x23000052, 0x04: 0}
        self.dp_ctrl = 0
        self.demcr = 0
        self.dcrdr = 0
        self.reset_seen = True
        self.halts = 0
        self.pcsr = None
        self._open = False
        ids = lambda part: struct.pack("<12I", 4, 0, 0, 0, part & 0xFF, 0xB0 | part >> 8, 0x0B, 0, 0x0D, 0xE0, 0x05, 0xB1)
        rom_ids = struct.pack("<12I", 0, 0, 0, 0, 0x13, 0x04, 0x0A, 0, 0x0D, 0x10, 0x05, 0xB1)  # ST, part 0x413
        self.fixed = {ROM: struct.pack("<2I", 0xFFF0F003, 0), ROM + 0xFD0: rom_ids, 0xE000EFD0: ids(0x00C)}

    description = property(lambda s: "Simulated ST-Link")
    vendor_name = property(lambda s: "Test")
    product_name = property(lambda s: "Simulated ST-Link")
    unique_id = property(lambda s: "SIM0001")
    supported_wire_protocols = property(lambda s: [DebugProbe.Protocol.DEFAULT, DebugProbe.Protocol.SWD])
    wire_protocol = property(lambda s: DebugProbe.Protocol.SWD)
    is_open = property(lambda s: s._open)
    capabilities = property(lambda s: {DebugProbe.Capability.SWJ_SEQUENCE})

    def open(self): self._open = True
    def close(self): self._open = False
    def connect(self, protocol=None): pass
    def disconnect(self): pass
    def swj_sequence(self, length, bits): pass
    def set_clock(self, frequency): pass
    def reset(self): self.t.reset(False)
    def assert_reset(self, asserted): pass
    def is_reset_asserted(self): return False
    def flush(self): pass

    # ---- the chip's memory as the debug port sees it
    def _read(self, a):
        for base, data in self.fixed.items():
            if base <= a < base + len(data):
                return struct.unpack_from("<I", data, a - base)[0]
        if ROM <= a < ROM + 0x1000 or 0xE000EFC0 <= a < 0xE000F000:
            return 0
        if a == DHCSR:
            v = 1 | (1 << 16) | (0x20002 if self.t.state() == "halted" else 0) | (self.reset_seen << 25)
            self.reset_seen = False
            return v
        if a == DCRDR:
            return self.dcrdr
        if a == DEMCR:
            return self.demcr
        if a == 0xE000101C and self.pcsr:
            return self.pcsr()
        return self.t.u32(a)

    def _write(self, a, v):
        if a == DHCSR:
            if v >> 16 == 0xA05F:
                if v & 2 and self.t.state() != "halted":
                    self.halts += 1
                    self.t.halt()
                elif not v & 2 and self.t.state() == "halted":
                    self.t.step() if v & 4 else self.t.resume()
        elif a == DCRSR:
            sel = v & 0x7F
            if sel == 20:
                g = self.t.reg
                self.dcrdr = g("control") << 24 | g("faultmask") << 16 | g("basepri") << 8 | g("primask")
            else:
                self.dcrdr = self.t.reg(REGSEL[sel])
        elif a == DCRDR:
            self.dcrdr = v
        elif a == DEMCR:
            self.demcr = v
        else:
            self.t.w32(a, v)

    # ---- debug port and access port
    def _now(self, v, now): return v if now else (lambda: v)

    def read_dp(self, addr, now=True):
        v = {0: 0x2BA01477, 4: self.dp_ctrl | (self.dp_ctrl & 0x50000000) << 1}.get(addr & 0xF, 0)
        return self._now(v, now)

    def write_dp(self, addr, data):
        if addr & 0xF == 4:
            self.dp_ctrl = data & 0x50000F00

    def _ap_read(self, addr):
        if addr >> 24:
            return 0  # one access port only
        r = addr & 0xFF
        if r == 0x0C:
            v = self._read(self.ap[4] & ~3)
            self.ap[4] += {0: 1, 1: 2, 2: 4}[self.ap[0] & 7] if self.ap[0] & 0x30 else 0
            return v
        if r == 0:
            return self.ap[0] | 0x40  # DeviceEn
        return {0xFC: 0x24770011, 0xF8: ROM | 3, 0xF4: 0}.get(r, self.ap.get(r, 0))

    def read_ap(self, addr, now=True):
        return self._now(self._ap_read(addr), now)

    def write_ap(self, addr, data):
        r = addr & 0xFF
        if r == 0x0C:
            a, size = self.ap[4], 1 << (self.ap[0] & 7)
            if size == 4:
                self._write(a, data)
            else:
                self.t.write(a, ((data >> 8 * (a & 3)) & ((1 << 8 * size) - 1)).to_bytes(size, "little"))
            self.ap[4] += size if self.ap[0] & 0x30 else 0
        else:
            self.ap[r] = data

    def read_ap_multiple(self, addr, count=1, now=True):
        a = self.ap[4]
        if addr >> 24 == 0 and addr & 0xFF == 0x0C and 0x20000000 <= a < 0x40000000 and self.ap[0] & 0x37 in (0x12, 0x22):
            self.ap[4] += 4 * count  # QEMU pauses for each access, so fetch RAM blocks in one go
            return self._now(list(struct.unpack(f"<{count}I", self.t.read(a, 4 * count))), now)
        return self._now([self._ap_read(addr) for _ in range(count)], now)

    def write_ap_multiple(self, addr, values):
        for v in values:
            self.write_ap(addr, v)
