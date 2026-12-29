"""GDB Remote Serial Protocol client.

OpenOCD, ST-LINK_gdbserver, JLinkGDBServer, Black Magic Probe and QEMU all speak this,
so one small client covers every probe that pyOCD doesn't.
"""
from __future__ import annotations

import re
import select
import socket
import time
import xml.etree.ElementTree as ET


RV_NAMES = ["zero", "ra", "sp", "gp", "tp", "t0", "t1", "t2", "s0", "s1", *(f"a{i}" for i in range(8)), *(f"s{i}" for i in range(2, 12)),
            "t3", "t4", "t5", "t6"]
CSR = {"mstatus": 0x300, "misa": 0x301, "mie": 0x304, "mtvec": 0x305, "mscratch": 0x340, "mepc": 0x341, "mcause": 0x342, "mtval": 0x343, "mip": 0x344,
       "mvendorid": 0xF11, "marchid": 0xF12, "mimpid": 0xF13, "mhartid": 0xF14}

# Register numbers in Espressif's GDB (`maint print remote-registers`). They differ between chips.
_XT = ("windowbase", "windowstart", "ps", "epc1", "interrupt", "intenable", "exccause", "excvaddr", "debugcause", "prid", "sar")
_XT_NUM = {
    "esp32": (69, 70, 73, 116, 138, 141, 143, 149, 144, 146, 68),
    "esp32s2": (66, 67, 70, 82, 104, 107, 109, 115, 110, 112, 65),
    "esp32s3": (69, 70, 73, 139, 161, 164, 166, 172, 167, 169, 68),
}


def _xtensa_regs(chip: str) -> dict[str, tuple[int, int]]:
    key = next((k for k in ("esp32s3", "esp32s2") if chip.startswith(k)), "esp32")
    return {"pc": (0, 32)} | {f"ar{i}": (i + 1, 32) for i in range(64)} | {n: (r, 32) for n, r in zip(_XT, _XT_NUM[key])}


class RspError(RuntimeError):
    pass


class Rsp:
    def __init__(self, host: str, port: int, timeout: float = 5.0, machine: str | None = None, chip: str = ""):
        """machine and chip only matter for servers that don't describe their registers."""
        self.timeout = timeout
        self.machine, self.chip = machine, chip.lower().replace("-", "")
        self.buf = b""
        self.sock = socket.create_connection((host, port), timeout)
        self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self.running = False
        self.last_stop = ""
        self.sock.sendall(b"+")
        feats = self.cmd("qSupported:multiprocess-;swbreak+;hwbreak+;qXfer:features:read+")
        self.packet_size = int(m[1], 16) if (m := re.search(r"PacketSize=([0-9a-fA-F]+)", feats)) else 1024
        self.regs = self._load_regs() if "qXfer:features:read+" in feats else self._default_regs()
        self.last_stop = self.cmd("?")

    # ---- packets
    def _fill(self, deadline: float) -> None:
        left = deadline - time.monotonic()
        if left <= 0 or not select.select([self.sock], [], [], left)[0]:
            raise TimeoutError("The GDB server did not answer in time")
        data = self.sock.recv(65536)
        if not data:
            raise ConnectionError("The GDB server closed the connection")
        self.buf += data

    def _recv(self, timeout: float | None = None) -> str:
        deadline = time.monotonic() + (self.timeout if timeout is None else timeout)
        while True:
            start = self.buf.find(b"$")
            end = self.buf.find(b"#", start + 1) if start >= 0 else -1
            if start >= 0 and end >= 0 and len(self.buf) >= end + 3:
                raw, given = self.buf[start + 1:end], self.buf[end + 1:end + 3]
                self.buf = self.buf[end + 3:]
                if sum(raw) & 0xFF != int(given, 16):
                    self.sock.sendall(b"-")
                    continue
                self.sock.sendall(b"+")
                return self._decode(raw)
            self._fill(deadline)

    @staticmethod
    def _decode(raw: bytes) -> str:
        out = bytearray()
        i = 0
        while i < len(raw):
            c = raw[i]
            if c == 0x7D and i + 1 < len(raw):
                out.append(raw[i + 1] ^ 0x20)
                i += 2
            elif c == 0x2A and out and i + 1 < len(raw):
                out.extend(bytes([out[-1]]) * (raw[i + 1] - 29))
                i += 2
            else:
                out.append(c)
                i += 1
        return out.decode("latin-1")

    def _send(self, body: str) -> None:
        b = body.encode("latin-1")
        self.sock.sendall(b"$" + b + b"#%02x" % (sum(b) & 0xFF))

    def cmd(self, body: str, timeout: float | None = None) -> str:
        if self.running:
            raise RspError("The target is running")
        self._send(body)
        while True:
            r = self._recv(timeout)
            if r.startswith("O") and r != "OK":  # console output from the server
                continue
            return r

    def _ok(self, body: str, what: str) -> None:
        r = self.cmd(body)
        if r != "OK":
            raise RspError(f"{what} failed: {r or 'not supported by this GDB server'}")

    def monitor(self, text: str, timeout: float = 10) -> str:
        self._send("qRcmd," + text.encode().hex())
        out = ""
        while True:
            r = self._recv(timeout)
            if r == "OK":
                return out
            if r == "":
                raise RspError("This GDB server has no monitor commands")
            if re.fullmatch(r"E[0-9a-fA-F]{2}", r):
                raise RspError(f"monitor {text} failed: {r} {out}")
            hexed = r[1:] if r.startswith("O") else r
            try:
                out += bytes.fromhex(hexed).decode(errors="replace")
            except ValueError:
                out += r
            if not r.startswith("O"):
                return out

    # ---- registers
    def _default_regs(self) -> dict[str, tuple[int, int]]:
        if self.machine == "xtensa":
            return _xtensa_regs(self.chip)
        if self.machine == "riscv":
            return {n: (i, 32) for i, n in enumerate([*RV_NAMES, "pc"])} | {n: (65 + c, 32) for n, c in CSR.items()}
        if self.machine == "avr":
            return {f"r{i}": (i, 8) for i in range(32)} | {"sreg": (32, 8), "sp": (33, 16), "pc": (34, 32)}
        names = [f"r{i}" for i in range(13)] + ["sp", "lr", "pc"]
        return {**{n: (i, 32) for i, n in enumerate(names)}, "xpsr": (25, 32)}

    def _xfer(self, annex: str) -> str:
        out, off = "", 0
        while True:
            r = self.cmd(f"qXfer:features:read:{annex}:{off:x},{min(self.packet_size - 8, 2048):x}")
            if r[:1] not in ("m", "l"):
                raise RspError(f"Could not read the target description: {r}")
            out += r[1:]
            off += len(r) - 1
            if r[0] == "l":
                return out

    def _load_regs(self) -> dict[str, tuple[int, int]]:
        regs: dict[str, tuple[int, int]] = {}
        n, arch = 0, ""

        def walk(annex: str) -> None:
            nonlocal n
            nonlocal arch
            text = re.sub(r"<!DOCTYPE[^>]*>", "", self._xfer(annex)).replace("<xi:include", "<include")  # often sent without its xmlns
            for el in ET.fromstring(text).iter():
                tag = el.tag.split("}")[-1]
                if tag == "architecture":
                    arch = (el.text or "").strip().lower()
                elif tag == "include":
                    walk(el.get("href"))
                elif tag == "reg":
                    n = int(el.get("regnum", n))
                    regs[el.get("name").lower()] = (n, int(el.get("bitsize")))
                    n += 1
        try:
            walk("target.xml")
        except (RspError, ET.ParseError):
            return self._default_regs()
        self.machine = next((m for m in ("riscv", "xtensa", "avr", "arm") if arch.startswith(m)), self.machine)
        if arch.startswith("riscv:rv64") or regs.get("pc", (0, 32))[1] == 64:
            raise RspError("This is a 64-bit core. Only 32-bit cores are supported")
        # A server may describe only some registers. Xtensa needs its whole window file, so use the known numbering then.
        if self.machine == "xtensa" and "windowbase" not in regs:
            return self._default_regs()
        return regs or self._default_regs()

    def threads(self) -> list[int]:
        """Thread numbers as the server gives them: cores, or RTOS tasks if the server knows the RTOS."""
        out, r = [], self.cmd("qfThreadInfo")
        while r.startswith("m"):
            out += [int(x.rpartition(".")[2], 16) for x in r[1:].split(",") if x]
            r = self.cmd("qsThreadInfo")
        return out

    def select(self, thread: int) -> None:
        self._ok(f"Hg{thread:x}", f"Selecting core {thread}")

    def read_reg(self, name: str) -> int:
        if name not in self.regs:
            raise KeyError(f"This GDB server does not expose register '{name}'")
        r = self.cmd(f"p{self.regs[name][0]:x}")
        if not re.fullmatch(r"(?:[0-9a-fA-F]{2})+", r):
            raise RspError(f"Reading {name} failed: {r or 'unsupported'}")
        return int.from_bytes(bytes.fromhex(r), "little")

    # ---- memory
    def read(self, addr: int, length: int) -> bytes:
        out = b""
        step = max(4, min((self.packet_size - 16) // 2, 1024) & ~3)
        while len(out) < length:
            n = min(step, length - len(out))
            r = self.cmd(f"m{addr + len(out):x},{n:x}")
            if re.fullmatch(r"E[0-9a-fA-F]{2}", r) or not r:
                raise RspError(f"Reading {n} bytes at {addr + len(out):#010x} failed ({r or 'no reply'})")
            out += bytes.fromhex(r)
        return out[:length]

    def write(self, addr: int, data: bytes) -> None:
        step = max(4, min((self.packet_size - 32) // 2, 1024) & ~3)
        for i in range(0, len(data), step):
            chunk = data[i:i + step]
            self._ok(f"M{addr + i:x},{len(chunk):x}:{chunk.hex()}", f"Writing at {addr + i:#010x}")

    # ---- run control
    def cont(self) -> None:
        if not self.running:
            self._send("c")
            self.running = True

    def poll(self) -> bool:
        """True if the target has stopped by itself, for example at a breakpoint."""
        if not self.running:
            return True
        while True:
            try:
                r = self._recv(0.02)
            except TimeoutError:
                return False
            if r[:1] in ("T", "S"):
                self.running, self.last_stop = False, r
                return True

    def interrupt(self) -> None:
        if not self.running:
            return
        self.sock.sendall(b"\x03")
        while True:
            r = self._recv()
            if r[:1] in ("T", "S"):
                self.running, self.last_stop = False, r
                return

    def step(self) -> None:
        r = self.cmd("s")
        self.last_stop = r

    def breakpoint(self, addr: int, on: bool) -> None:
        if self.machine in (None, "arm"):
            addr &= ~1
        kind = {"xtensa": 3, "riscv": 4 if on and self.read(addr, 1)[0] & 3 == 3 else 2}.get(self.machine or "", 2)
        self._ok(f"{'Z' if on else 'z'}1,{addr:x},{kind}", "Setting a hardware breakpoint" if on else "Clearing a breakpoint")

    def watchpoint(self, addr: int, size: int, on: bool) -> None:
        self._ok(f"{'Z' if on else 'z'}2,{addr:x},{size:x}", "Setting a watchpoint" if on else "Clearing a watchpoint")

    def close(self) -> None:
        try:
            self.interrupt()
            self.cmd("D")
        except (OSError, RspError):
            pass
        finally:
            self.sock.close()
