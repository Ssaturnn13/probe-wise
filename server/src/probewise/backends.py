"""Two ways to reach the target, behind one interface.

PyocdTarget drives ST-Link, J-Link and CMSIS-DAP probes directly and reads memory while
the CPU keeps running. GdbTarget talks to any GDB server; that protocol has to stop the CPU
for each access, so it does so briefly and starts it again.
"""
from __future__ import annotations

import struct
from contextlib import contextmanager
from pathlib import Path


class TargetError(RuntimeError):
    pass


CORE_REGS = [f"r{i}" for i in range(13)] + ["sp", "lr", "pc", "xpsr"]
SPECIAL_REGS = ["msp", "psp", "primask", "basepri", "faultmask", "control"]


class Target:
    name = ""
    live_reads = False  # can memory be read without stopping the CPU?
    machine: str | None = "arm"

    def read(self, addr: int, length: int) -> bytes: ...
    def write(self, addr: int, data: bytes) -> None: ...
    def reg(self, name: str) -> int: ...
    def state(self) -> str: ...
    def halt(self) -> None: ...
    def resume(self) -> None: ...
    def step(self) -> None: ...
    def reset(self, halt: bool) -> None: ...
    def breakpoint(self, addr: int, on: bool) -> None: ...
    def watchpoint(self, addr: int, size: int, on: bool) -> None: ...
    def close(self) -> None: ...

    def cores(self) -> list[int]:
        """Numbers of the CPU cores that select() accepts."""
        return [0]

    def select(self, core: int) -> None:
        """Choose the core whose registers reg() reads, until the CPU runs again."""

    def u32(self, addr: int) -> int:
        return struct.unpack("<I", self.read(addr, 4))[0]

    def w32(self, addr: int, value: int) -> None:
        self.write(addr, struct.pack("<I", value & 0xFFFFFFFF))

    @contextmanager
    def paused(self):
        """Hold the CPU still for a consistent look, then put it back as it was."""
        was_running = self.state() != "halted"
        if was_running:
            self.halt()
        try:
            yield
        finally:
            if was_running:
                self.resume()


class GdbTarget(Target):
    RESET = {
        "openocd": ("reset run", "reset halt"),
        "stlink": ("reset", "reset"),
        "jlink": ("reset", "reset"),
        "blackmagic": ("reset", "reset"),
        "qemu": ("system_reset", "system_reset"),
    }

    ALIAS = {"s0": "fp", "fp": "s0", "mtval": "mbadaddr", "sreg": "sr"}

    def __init__(self, address: str, server: str = "openocd", machine: str | None = None, chip: str = ""):
        from .rsp import CSR, Rsp, RspError
        host, _, port = address.rpartition(":")
        try:
            self.rsp = Rsp(host or "127.0.0.1", int(port), machine=machine, chip=chip)
        except OSError as e:
            raise TargetError(f"No GDB server answers at {address} ({e}). Start it first, for example: openocd -f interface/stlink.cfg "
                              "-f target/stm32f4x.cfg, or for an ESP32-S3 on its own USB port: openocd -f board/esp32s3-builtin.cfg") from e
        except RspError as e:
            raise TargetError(str(e)) from e
        self.server = server
        self.machine = self.rsp.machine
        self._csr = CSR
        try:
            ids = self.rsp.threads()
        except Exception:
            ids = []
        # Large numbers are RTOS tasks, not cores: the server is RTOS-aware and shows the running task's registers.
        self._cores = ids if 1 < len(ids) <= 8 and max(ids) <= 64 else [0]
        self.note = ""
        if self.machine == "xtensa" and not chip.upper().startswith("ESP32") and "exccause" in self.rsp.regs:
            self.note = "WARNING: register numbers differ between ESP32, S2 and S3, and `chip` is not set. Assuming ESP32: set `chip` and reconnect."
        if self.machine in ("xtensa", "riscv") and any(i > 64 for i in ids):
            self.note = ("This GDB server lists RTOS tasks instead of cores, so only the current core's registers can be read. For both cores, start "
                         "OpenOCD with: -c 'set ESP_RTOS hwthread'")
        self.name = f"{server} GDB server at {address}"
        # A GDB server stops the CPU when a client attaches. Let it carry on.
        self.rsp.cont()

    @contextmanager
    def _stopped(self):
        was = not self.rsp.poll()
        if was:
            self.rsp.interrupt()
        try:
            yield
        finally:
            if was:
                self.rsp.cont()

    def read(self, addr, length):
        with self._stopped():
            return self.rsp.read(addr, length)

    def write(self, addr, data):
        with self._stopped():
            self.rsp.write(addr, data)

    def reg(self, name):
        if not self.rsp.poll():
            raise TargetError("The CPU is running. Halt it to read its registers.")
        try:
            return self.rsp.read_reg(name)
        except KeyError:
            if (other := self.ALIAS.get(name)) in self.rsp.regs:
                return self.rsp.read_reg(other)
            if self.machine == "riscv" and name in self._csr:
                self.rsp.regs[name] = (65 + self._csr[name], 32)  # GDB's fixed numbering for these
                return self.rsp.read_reg(name)
            if name == "xpsr" and "cpsr" in self.rsp.regs:
                return self.rsp.read_reg("cpsr")
            raise TargetError(f"This GDB server does not expose '{name}'") from None

    def cores(self):
        return self._cores

    def select(self, core):
        if len(self._cores) > 1:
            self.rsp.select(core)

    def state(self):
        return "halted" if self.rsp.poll() else "running"

    def halt(self):
        if not self.rsp.poll():
            self.rsp.interrupt()

    def resume(self):
        if self.rsp.poll():
            self.rsp.cont()

    def step(self):
        self.halt()
        self.rsp.step()

    def reset(self, halt):
        if self.server not in self.RESET:
            raise TargetError(f"No reset command is known for gdb_server '{self.server}'")
        self.halt()
        self.rsp.monitor(self.RESET[self.server][1 if halt else 0])
        if not halt:
            self.rsp.cont()

    def breakpoint(self, addr, on):
        with self._stopped():
            self.rsp.breakpoint(addr, on)

    def watchpoint(self, addr, size, on):
        with self._stopped():
            self.rsp.watchpoint(addr, size, on)

    def close(self):
        self.rsp.close()


class PyocdTarget(Target):
    live_reads = True

    def __init__(self, chip: str | None = None, uid: str | None = None, session=None, under_reset: bool = False):
        from pyocd.core.helpers import ConnectHelper
        options = {"connect_mode": "under-reset" if under_reset else "attach", "resume_on_disconnect": True, "auto_unlock": False}
        self.note = ""
        if session is None:
            options["target_override"] = self.pack_name(chip) or "cortex_m"
            if options["target_override"] == "cortex_m":
                self.note = ("Connected as a generic Cortex-M: everything works except flashing. "
                             "To flash, install the chip's pack: pyocd pack install <part>")
            session = ConnectHelper.session_with_chosen_probe(unique_id=uid, blocking=False, return_first=uid is None, options=options)
            if session is None:
                raise TargetError("No debug probe found. Check the USB cable, that nothing else (STM32CubeIDE, OpenOCD) holds the probe, "
                                  "and on Linux that the udev rules are installed.")
        self.session = session
        try:
            session.open()
        except Exception as e:
            try:
                session.close()
            except Exception:
                pass
            raise TargetError(f"The probe answered but the chip did not: {e}. Check power, SWDIO/SWCLK/GND, and that the firmware doesn't "
                              "reuse the SWD pins or sleep deeply. Connecting under reset often helps.") from e
        self.core = session.board.target.selected_core or session.board.target
        self.name = f"{session.probe.description} [{session.probe.unique_id}]"

    @staticmethod
    def pack_name(chip: str | None) -> str | None:
        """The pyOCD target for a part number, if its flash support is installed."""
        if not chip:
            return None
        from pyocd.target import TARGET
        from pyocd.target.pack.pack_target import ManagedPacks
        want = chip.lower()
        try:
            ManagedPacks.populate_target(want)
        except Exception:
            pass
        names = set(TARGET)
        if want in names:
            return want
        # Pack names end in x for the package and temperature code: stm32f407vgtx.
        for n in sorted(names, key=len, reverse=True):
            if len(n) >= 9 and want.startswith(n.rstrip("x")):
                return n
        for n in sorted(names):
            if len(want) >= 11 and n.rstrip("x").startswith(want.rstrip("x")):
                return n
        return None

    def _do(self, what, fn, *a, **k):
        from pyocd.core.exceptions import Error
        try:
            return fn(*a, **k)
        except Error as e:
            raise TargetError(f"{what} failed: {e}") from e

    def read(self, addr, length):
        # Peripheral registers must be read at their own width, not byte by byte.
        if length in (2, 4) and addr % length == 0:
            v = self._do(f"Reading {addr:#010x}", self.core.read_memory, addr, length * 8)
            return v.to_bytes(length, "little")
        if addr % 4 == 0 and length % 4 == 0:
            words = self._do(f"Reading {length} bytes at {addr:#010x}", self.core.read_memory_block32, addr, length // 4)
            return struct.pack(f"<{len(words)}I", *words)
        return bytes(self._do(f"Reading {length} bytes at {addr:#010x}", self.core.read_memory_block8, addr, length))

    def write(self, addr, data):
        if len(data) in (2, 4) and addr % len(data) == 0:
            self._do(f"Writing {addr:#010x}", self.core.write_memory, addr, int.from_bytes(data, "little"), len(data) * 8)
        else:
            self._do(f"Writing at {addr:#010x}", self.core.write_memory_block8, addr, list(data))
        self._do("Writing", self.core.flush)

    def reg(self, name):
        if self.state() != "halted":
            raise TargetError("The CPU is running. Halt it to read its registers.")
        return self._do(f"Reading {name}", self.core.read_core_register, name)

    def state(self):
        return self._do("Reading the CPU state", self.core.get_state).name.lower()

    def halt(self):
        self._do("Halting", self.core.halt)

    def resume(self):
        self._do("Resuming", self.core.resume)

    def step(self):
        self._do("Stepping", self.core.step)

    def reset(self, halt):
        self._do("Resetting", self.core.reset_and_halt if halt else self.core.reset)

    def breakpoint(self, addr, on):
        if on:
            if not self._do("Setting a breakpoint", self.core.set_breakpoint, addr & ~1):
                raise TargetError("No hardware breakpoint is free. Clear one first.")
        else:
            self._do("Clearing a breakpoint", self.core.remove_breakpoint, addr & ~1)

    def watchpoint(self, addr, size, on):
        from pyocd.core.target import Target as T
        if on:
            if not self._do("Setting a watchpoint", self.core.set_watchpoint, addr, size, T.WatchpointType.WRITE):
                raise TargetError("No watchpoint is free. Clear one first.")
        else:
            self._do("Clearing a watchpoint", self.core.remove_watchpoint, addr, size, T.WatchpointType.WRITE)

    def flash(self, image: Path) -> None:
        from pyocd.flash.file_programmer import FileProgrammer
        if self.session.board.target_type == "cortex_m":
            raise TargetError("Flashing needs the chip's pack. Set `chip` in the board profile, run `pyocd pack install <part>`, and reconnect.")
        self._do("Flashing", FileProgrammer(self.session, chip_erase="sector").program, str(image))

    def close(self):
        self.session.close()


def list_probes() -> list[dict]:
    from pyocd.core.helpers import ConnectHelper
    out = []
    for p in ConnectHelper.get_all_connected_probes(blocking=False, print_wait_message=False):
        b = getattr(p, "associated_board_info", None)
        out.append({"uid": p.unique_id, "name": p.description, "board": getattr(b, "name", "") or "", "chip": getattr(b, "target", "") or ""})
    return out
