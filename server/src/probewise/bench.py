"""Things measured through the probe beyond plain memory: RTT, serial, profiling, clocks, pins."""
from __future__ import annotations

import re
import struct
import time
from collections import Counter

from .backends import Target, TargetError
from .cortexm import CPUID, DEMCR, PCSR, SCR
from .elf import Elf
from .svd import Svd


# ---- SEGGER RTT, read through plain memory accesses, so any probe can do it ---------------

class Rtt:
    def __init__(self, t: Target, elf: Elf | None, ram: tuple[int, int] = (0x20000000, 0x20000)):
        self.t = t
        self.cb = elf.symbols["_SEGGER_RTT"][0] if elf and "_SEGGER_RTT" in elf.symbols else self._scan(ram)
        head = t.read(self.cb, 24)
        if not head.startswith(b"SEGGER RTT"):
            raise TargetError("The RTT control block is not initialised yet. Has the firmware reached its RTT setup?")
        self.up, self.down = struct.unpack_from("<ii", head, 16)
        if not (0 <= self.up <= 16 and 0 <= self.down <= 16):
            raise TargetError("The RTT control block is corrupted")

    def _scan(self, ram):
        start, size = ram
        step = 4096
        prev = b""
        for a in range(start, start + size, step):
            try:
                cur = self.t.read(a, step)
            except Exception:
                break
            i = (prev[-16:] + cur).find(b"SEGGER RTT\0\0\0\0\0\0")
            if i >= 0:
                return a - len(prev[-16:]) + i
            prev = cur
        raise TargetError("No RTT control block found. Set `elf` in the board profile, or check that the firmware uses RTT.")

    def _chan(self, up: bool, i: int):
        n = self.up if up else self.down
        if not 0 <= i < n:
            raise TargetError(f"There is no {'up' if up else 'down'} channel {i} (this firmware has {n})")
        a = self.cb + 24 + 24 * (i if up else self.up + i)
        _, buf, size, wr, rd, _ = struct.unpack("<6I", self.t.read(a, 24))
        if not buf or not size or wr >= size or rd >= size:
            raise TargetError(f"RTT channel {i} is not set up")
        return a, buf, size, wr, rd

    def read(self, i: int, limit: int) -> bytes:
        a, buf, size, wr, rd = self._chan(True, i)
        out = self.t.read(buf + rd, wr - rd) if wr >= rd else self.t.read(buf + rd, size - rd) + (self.t.read(buf, wr) if wr else b"")
        out = out[:limit]
        if out:
            self.t.w32(a + 16, (rd + len(out)) % size)
        return out

    def write(self, i: int, data: bytes) -> int:
        a, buf, size, wr, rd = self._chan(False, i)
        data = data[:(rd - wr - 1) % size]
        first = min(len(data), size - wr)
        if first:
            self.t.write(buf + wr, data[:first])
        if len(data) > first:
            self.t.write(buf, data[first:])
        self.t.w32(a + 12, (wr + len(data)) % size)
        return len(data)


def serial_exchange(port: str, baud: int, send: bytes, seconds: float, until: str = "", until_re: str = "") -> bytes:
    import re
    import serial
    try:
        with serial.serial_for_url(port, baudrate=baud, timeout=0.1) as s:
            if send:
                s.write(send)
                s.flush()
            out, end = b"", time.monotonic() + seconds
            while time.monotonic() < end and len(out) < 200_000:
                out += s.read(4096)
                if until and until.encode() in out or until_re and re.search(until_re.encode(), out):
                    break
            return out
    except (serial.SerialException, OSError) as e:
        raise TargetError(f"Can't use {port}: {e}. Another program may have it open, or the port name is wrong (see serial_ports).") from e


def console_run(port: str, baud: int, command: str, seconds: float) -> tuple[str, int | None]:
    """Run a shell command on a Linux board's serial console. Returns its output and exit status, or None if it never finished."""
    import re
    import secrets
    if "\n" in command or "\r" in command:
        raise TargetError("Send one command line at a time")
    tag = secrets.token_hex(4)
    # The marker is split in the text we send, so the console's echo of our own line can't match it.
    line = f"echo CB''{tag}; {command}; echo CB''{tag}:$?\n"
    raw = serial_exchange(port, baud, b"\n" + line.encode(), seconds, until_re=rf"CB{tag}:\d+")
    text = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", raw.decode(errors="replace")).replace("\r", "")
    m = re.search(rf"CB{tag}\n(.*?)CB{tag}:(\d+)", text, re.S | re.M)
    if m:
        return m[1].strip("\n"), int(m[2])
    return text.strip(), None


# ---- where the CPU spends its time --------------------------------------------------------

def profile(t: Target, elf: Elf | None, samples: int, seconds: float, may_halt: bool) -> str:
    pcs: list[int] = []
    asleep = 0
    how = ""
    if t.live_reads and (t.u32(CPUID) >> 4) & 0xFFF != 0xC20:
        demcr = t.u32(DEMCR)
        if not demcr & (1 << 24):
            t.w32(DEMCR, demcr | (1 << 24))  # TRCENA: switches the trace block on, no effect on the program
        probe = [t.u32(PCSR) for _ in range(8)]
        if any(p not in (0, 0xFFFFFFFF) for p in probe) or all(p == 0xFFFFFFFF for p in probe):
            how = "sampled from DWT_PCSR without stopping the CPU"
            end = time.monotonic() + seconds
            gap = seconds / samples
            while len(pcs) + asleep < samples and time.monotonic() < end:
                p = t.u32(PCSR)
                if p == 0xFFFFFFFF:
                    asleep += 1
                else:
                    pcs.append(p)
                time.sleep(min(gap, 0.002) * 0.5)
    if not how:
        if not may_halt:
            return ("This core or connection can't sample the program counter while running. Call again with may_halt=true to sample by "
                    "stopping the CPU briefly each time, if that is safe on this board.")
        how = "sampled by stopping the CPU briefly each time, so timing was disturbed"
        end = time.monotonic() + seconds
        if len(t.cores()) > 1:
            how += f". All {len(t.cores())} cores are counted together"
        while len(pcs) < samples and time.monotonic() < end:
            with t.paused():
                for c in t.cores():
                    t.select(c)
                    pcs.append(t.reg("pc"))
            time.sleep(0.0007 * (1 + len(pcs) % 7))
    total = len(pcs) + asleep
    if not total:
        return "No samples were taken."
    names = Counter()
    for p in pcs:
        f = elf.function_at(p) if elf else None
        names[f[2] if f else f"{p & ~0xFF:#010x}.."] += 1
    out = [f"{total} samples, {how}."]
    if asleep:
        out.append(f"  {100 * asleep / total:5.1f}%  asleep (WFI/WFE) or halted")
    out += [f"  {100 * c / total:5.1f}%  {n}" for n, c in names.most_common(15)]
    out.append(f"With {total} samples, treat differences under {100 / total ** 0.5:.0f} points as noise.")
    return "\n".join(out)


# ---- clocks and low power -----------------------------------------------------------------

def power_report(t: Target, svd: Svd | None) -> str:
    out = []
    if t.machine in (None, "arm"):
        scr = t.u32(SCR)
        out.append(f"SCR={scr:#x}: WFI/WFE enters {'DEEP sleep (Stop/Standby, as the power controller is set)' if scr & 4 else 'plain Sleep'}"
           f"{', sleep-on-exit is on' if scr & 2 else ''}{', SEVONPEND is on' if scr & 16 else ''}.")
    if not svd:
        return "\n".join(out + ["Set `svd` in the board profile to list clocks and the power controller."])
    rcc = next((svd.peripherals[n] for n in ("RCC", "RCU", "DPORT", "SYSTEM", "PCR", "HP_SYS_CLKRST", "PRCI") if n in svd.peripherals), None)
    if rcc and rcc.name not in ("RCC", "RCU"):
        out.append(f"Clock control registers of {rcc.name}:")
        for r in sorted(rcc.registers.values(), key=lambda r: r.offset):
            if re.search(r"CLK|PLL|CONF$", r.name.upper()) and "write-only" not in r.access and not r.read_side_effect:
                v = t.u32(r.address)
                on = [f.name if f.width == 1 else f"{f.name}={f.get(v)}" for f in r.fields if f.get(v)]
                if on:
                    out.append(f"  {r.name}: {', '.join(on)}")
    elif rcc:
        clocked = []
        for r in sorted(rcc.registers.values(), key=lambda r: r.offset):
            if not any(k in r.name.upper() for k in ("ENR", "ENABLER")) or "LPENR" in r.name.upper() or "SMENR" in r.name.upper():
                continue
            v = t.u32(r.address)
            on = [f.name for f in r.fields if f.width == 1 and f.get(v) and f.name.upper().endswith("EN")]
            if on:
                clocked.append(f"  {r.name}: {', '.join(on)}")
        out += ["Peripheral clocks that are on (each one costs current):"] + (clocked or ["  none"])
        for name in ("CR", "CFGR", "CFGR1", "PLLCFGR", "CSR"):
            r = rcc.registers.get(name)
            if r:
                v = t.u32(r.address)
                on = [f"{f.name}={f.get(v)}" for f in r.fields if f.get(v)]
                out.append(f"RCC.{name}={v:#010x}: {', '.join(on) or 'all zero'}")
    for p in ("PWR", "PWRC"):
        if p in svd.peripherals:
            for r in list(svd.peripherals[p].registers.values())[:4]:
                v = t.u32(r.address)
                out.append(f"{r.full_name}={v:#010x}: {', '.join(f'{f.name}={f.get(v)}' for f in r.fields if f.get(v)) or 'all zero'}")
    dbg = [r for p in svd.peripherals.values() if p.name.upper() in ("DBG", "DBGMCU") for r in p.registers.values() if r.name.upper().endswith("CR")]
    for r in dbg[:1]:
        v = t.u32(r.address)
        on = [f.name for f in r.fields if f.get(v) and ("STOP" in f.name.upper() or "SLEEP" in f.name.upper() or "STANDBY" in f.name.upper() or "STDBY" in f.name.upper())]
        if on:
            out.append(f"{r.full_name}: {', '.join(on)} set. The debugger is keeping clocks on in low-power modes, so current measured now is too high.")
    out.append("Measure current with the debugger detached and after a power cycle: an attached probe alone can add milliamps.")
    return "\n".join(out)


# ---- one pin ------------------------------------------------------------------------------

def pin_state(t: Target, svd: Svd, pin: str) -> str:
    import re
    m = re.fullmatch(r"P?([A-K])(\d{1,2})", pin.strip().upper())
    if not m or int(m[2]) > 15:
        raise TargetError("Name an STM32 pin like PA5")
    port, n = f"GPIO{m[1]}", int(m[2])
    p = svd.peripherals.get(port)
    if not p:
        raise TargetError(f"{svd.device} has no {port}")
    if "MODER" not in p.registers:
        raise TargetError("This GPIO block has no MODER register (STM32F1, or not an STM32). Read it with reg_read instead.")
    rd = lambda name: t.u32(p.registers[name].address)
    moder, otyper, ospeedr, pupdr, idr, odr = (rd(x) for x in ("MODER", "OTYPER", "OSPEEDR", "PUPDR", "IDR", "ODR"))
    rcc = svd.peripherals.get("RCC")
    clock = ""
    if rcc:
        for r in rcc.registers.values():
            for f in r.fields:
                if f.name.upper() in (f"GPIO{m[1]}EN", f"IOP{m[1]}EN") and "LP" not in r.name.upper() and "SM" not in r.name.upper():
                    if not f.get(t.u32(r.address)):
                        clock = f"  PROBLEM: {port}'s clock is off ({r.full_name}.{f.name}=0), so these values mean nothing and writes are ignored.\n"
    mode = (moder >> 2 * n) & 3
    text = ["input", "output", "alternate function", "analog"][mode]
    if mode == 2:
        name = "AFRL" if n < 8 else "AFRH"
        reg = p.registers.get(name) or p.registers.get("AFR1" if n < 8 else "AFR2")
        if reg:
            text += f" AF{(t.u32(reg.address) >> 4 * (n % 8)) & 15}"
    return (f"P{m[1]}{n}: {text}, {['push-pull', 'open-drain'][otyper >> n & 1]}, speed {(ospeedr >> 2 * n) & 3}, "
            f"pull {['none', 'up', 'down', 'reserved'][(pupdr >> 2 * n) & 3]}. Pin reads {idr >> n & 1}, output latch {odr >> n & 1}.\n{clock}"
            "Look the AF number up in the datasheet's alternate-function table for this pin (doc_search, then doc_read with layout=true).")
