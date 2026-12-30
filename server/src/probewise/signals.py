"""Signals over time, from three places: the board's memory read again and again through the probe, a buffer of samples that the
firmware filled, or a file from a logic analyzer or oscilloscope.

Each answer lists the moments worth looking at as "at 12.3456 ms: ...". debug_map turns those times into marks on the drawing.
"""
from __future__ import annotations

import bisect
import contextlib
import csv
import re
import statistics
import time
from dataclasses import dataclass, field
from pathlib import Path

from .backends import Target, TargetError
from .elf import Elf
from .svd import Svd

MAX_POINTS = 200_000  # kept for drawing, over all channels
MAX_FILE = 200 << 20


@dataclass
class Channel:
    name: str
    kind: str  # digital: 0 and 1, held between changes. steps: a number held between changes. analog: samples joined by a line. state: names
    t: list[float] = field(default_factory=list)
    v: list = field(default_factory=list)

    def add(self, t: float, v) -> None:
        if self.kind == "analog" or not self.v or self.v[-1] != v:
            self.t.append(t)
            self.v.append(v)

    def at(self, t: float):
        i = bisect.bisect_right(self.t, t) - 1
        return self.v[max(i, 0)]


@dataclass
class Event:
    t0: float
    text: str
    channels: list[str]
    t1: float | None = None
    bad: bool = True


@dataclass
class Capture:
    channels: list[Channel]
    t0: float
    t1: float
    source: str
    gap: float = 0  # polled: the longest time between two samples
    events: list[Event] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def data(self) -> dict:
        room = MAX_POINTS // max(1, len(self.channels))
        end = min([c.t[room] for c in self.channels if len(c.t) > room], default=self.t1)
        if end < self.t1:
            self.notes.append(f"Too many changes to keep them all for drawing: kept up to {ms(end)}. Use start_ms and end_ms to pick a part.")
        return {"t0": self.t0, "t1": end, "source": self.source, "gap": self.gap,
                "channels": [{"name": c.name, "kind": c.kind, "t": [round(x, 9) for x in c.t[:room]], "v": c.v[:room]} for c in self.channels],
                "events": [{"t0": e.t0, "t1": e.t1, "text": e.text, "channels": e.channels, "bad": e.bad} for e in self.events if e.t0 <= end]}


def ms(t: float) -> str:
    return f"{t * 1e3:.4f} ms"


def span(t: float) -> str:
    for unit, k in (("s", 1), ("ms", 1e3), ("us", 1e6)):
        if abs(t) * k >= 1:
            return f"{t * k:.4g} {unit}"
    return f"{t * 1e9:.3g} ns" if t else "0 s"


def hertz(f: float) -> str:
    for unit, k in (("MHz", 1e6), ("kHz", 1e3)):
        if f >= k:
            return f"{f / k:.4g} {unit}"
    return f"{f:.4g} Hz"


# ---- through the probe --------------------------------------------------------------------

class Source:
    """One thing to sample: where to read, and how to turn the bytes into a value."""

    def __init__(self, name: str, kind: str, addr: int, size: int, value):
        self.name, self.kind, self.addr, self.size, self.value = name, kind, addr, size, value


def _task_namer(t: Target, elf: Elf, struct: str, member: str):
    """From the address of a task to its name. Each name is read once."""
    names: dict[int, str] = {0: "free"}

    def name(raw: bytes) -> str:
        p = int.from_bytes(raw, "little")
        if p not in names:
            try:
                a, ty, _ = elf.evaluate(f"({struct} *){p:#x}->{member}", t.read)
                names[p] = elf.render(a, ty, t.read).strip('"').strip() or f"{p:#x}"
            except (KeyError, ValueError):
                names[p] = f"{p:#x}"
        return names[p]
    return name


def _running_task(t: Target, elf: Elf) -> Source:
    if "pxCurrentTCB" in elf.symbols or "pxCurrentTCBs" in elf.symbols:
        var, member = "pxCurrentTCBs[0]" if "pxCurrentTCBs" in elf.symbols else "pxCurrentTCB", "pcTaskName"
    elif "_kernel" in elf.symbols:
        var, member = "_kernel.cpus[0].current", "name"
    else:
        raise ValueError("'running task' needs FreeRTOS or Zephyr in the ELF")
    addr, ty, _ = elf.evaluate(var, t.read)
    return Source("running task", "state", addr, elf.ptr, _task_namer(t, elf, ty.target.name, member))


def _holder(t: Target, elf: Elf, lock: str) -> Source:
    """Which task holds a FreeRTOS mutex."""
    addr, ty, _ = elf.evaluate(lock, t.read)
    if ty.kind != "pointer":
        raise ValueError(f"{lock} is {ty.label()}, not a mutex handle")
    q = int.from_bytes(t.read(addr, elf.ptr), "little")
    if not q:
        raise ValueError(f"{lock} is NULL: the mutex has not been created yet")
    try:
        head, _, _ = elf.evaluate(f"(QueueDefinition *){q:#x}->pcHead", t.read)
        at, _, _ = elf.evaluate(f"(QueueDefinition *){q:#x}->u.xSemaphore.xMutexHolder", t.read)
        tcb = next(n for n in ("tskTaskControlBlock", "TCB_t", "tskTCB") if elf.type_named(n))
    except (KeyError, StopIteration):
        raise ValueError("'holder of ...' works with FreeRTOS mutexes, and needs the kernel's debug information") from None
    if any(t.read(head, elf.ptr)):  # the kernel marks a mutex with a NULL here
        raise ValueError(f"{lock} is a queue or a plain semaphore, and nobody holds those")
    return Source(f"holder of {lock}", "state", at, elf.ptr, _task_namer(t, elf, tcb, "pcTaskName"))


def _source(name: str, t: Target, elf: Elf | None, svd: Svd | None) -> Source:
    s = name.strip()
    if s.lower() in ("running task", "task"):
        if not elf:
            raise ValueError("'running task' needs the ELF")
        return _running_task(t, elf)
    if m := re.match(r"holder of (.+)", s, re.I):
        if not elf:
            raise ValueError("'holder of ...' needs the ELF")
        return _holder(t, elf, m[1].strip())
    if m := re.fullmatch(r"P([A-K])(\d{1,2})", s.upper()):
        port, n = f"GPIO{m[1]}", int(m[2])
        if not (elf and s in elf.symbols):
            p = svd.peripherals.get(port) if svd else None
            if not p or "IDR" not in p.registers or n > 15:
                raise ValueError(f"To record pin {s}, the board profile needs an SVD file with {port}.IDR (STM32)")
            return Source(s, "digital", p.registers["IDR"].address, 4, lambda raw, n=n: int.from_bytes(raw, "little") >> n & 1)
    first = re.match(r"\w*", s.lstrip("*("))[0]
    if svd and "." in s and first.upper() in svd.peripherals and not (elf and first in elf.symbols):
        _, reg, fld = svd.find(s)
        if reg is None:
            raise ValueError(f"{s} is a whole peripheral. Name one register, or a field: TIM2.CNT, USART2.CR1.UE")
        if reg.read_side_effect:
            raise ValueError(f"{reg.full_name} can't be recorded: {reg.read_side_effect}")
        one = fld and fld.width == 1
        return Source(s, "digital" if one else "steps", reg.address, reg.size // 8,
                      lambda raw: fld.get(int.from_bytes(raw, "little")) if fld else int.from_bytes(raw, "little"))
    if not elf:
        raise ValueError(f"'{s}' looks like a variable, and that needs the ELF. Set `elf` in the board profile.")
    addr, ty, bits = elf.evaluate(s, t.read)
    if ty.kind not in ("base", "enum", "pointer"):
        raise ValueError(f"{s} is {ty.label()}. Name one value in it, such as {s}[0] or {s}.member")
    if ty.kind == "enum":
        return Source(s, "state", addr, ty.size, lambda raw: ty.enums.get(elf.scalar(raw, ty, bits), str(elf.scalar(raw, ty, bits))))
    if ty.kind == "pointer":
        return Source(s, "state", addr, ty.size, lambda raw: elf.where(int.from_bytes(raw, "little")) if any(raw) else "NULL")
    boolean = "bool" in ty.name.lower() or bits and bits[1] == 1
    return Source(s, "digital" if boolean else "steps", addr, ty.size, lambda raw: elf.scalar(raw, ty, bits))


def record(t: Target, elf: Elf | None, svd: Svd | None, names: list[str], seconds: float) -> Capture:
    if not 1 <= len(names) <= 8:
        raise ValueError("Name 1 to 8 signals")
    if t.state() == "halted":
        raise TargetError("The CPU is halted, so nothing would change. Let it run first: target_control('resume') or 'reset'.")
    src = [_source(n, t, elf, svd) for n in names]
    # Values that share a register or a word come from the same read, so they really belong to the same instant.
    reads: dict[tuple[int, int], list[int]] = {}
    for i, s in enumerate(src):
        aligned = s.size <= 4 and s.addr % 4 + s.size <= 4 and s.addr >= 0x20000000 and not 0x40000000 <= s.addr < 0x60000000
        key = (s.addr & ~3, 4) if aligned else (s.addr, s.size)
        reads.setdefault(key, []).append(i)
    ch = [Channel(s.name, s.kind) for s in src]
    start = time.monotonic()
    end, last, gap, n = start + seconds, None, 0.0, 0
    limit = MAX_POINTS // len(src)
    while (now := time.monotonic()) < end and n < limit:
        got = []
        with contextlib.nullcontext() if t.live_reads else t.paused():  # stop once for all signals, not once for each
            for (addr, size), who in reads.items():
                a = time.monotonic()
                raw = t.read(addr, size)
                got.append(((a + time.monotonic()) / 2 - start, raw, addr, who))
            for at, raw, addr, who in got:  # a new task's name takes another read, so this belongs inside the pause
                for i in who:
                    off = src[i].addr - addr
                    ch[i].add(at, src[i].value(raw[off:off + src[i].size]))
        if last is not None:
            gap = max(gap, now - last)
        last, n = now, n + 1
        if not t.live_reads:
            time.sleep(0.001)  # give the firmware some time between two stops
    if n < 2:
        raise TargetError("The connection is too slow: fewer than two samples were taken")
    took = time.monotonic() - start
    c = Capture(ch, 0.0, took, "the board, read again and again through the debug probe", gap)
    c.notes.append(f"{n} samples in {took:.2f} s: about one every {span(took / n)}, and never more than {span(gap)} apart. "
                   f"Anything shorter can be missed, and times are only that exact.")
    if not t.live_reads:
        c.notes.append("This connection stops the CPU for each sample, so the firmware ran slower than normal.")
    return c


# ---- from a buffer the firmware filled ----------------------------------------------------

def from_buffer(t: Target, elf: Elf, name: str, rate: float, picks: dict[str, str], oldest: int) -> Capture:
    addr, ty, _ = elf.evaluate(name, t.read)
    if ty.kind != "array" or ty.target.kind != "base" or not ty.count:
        raise ValueError(f"{name} is {ty.label()}, not an array of numbers")
    if rate <= 0:
        raise ValueError("Give sample_rate_hz: how often the firmware stored a sample. Work it out from the timer or ADC registers, don't guess.")
    size, count = ty.target.size, min(ty.count, MAX_POINTS)
    if not 0 <= oldest < count:
        raise ValueError(f"oldest must be between 0 and {count - 1}")
    raw = b"".join(t.read(addr + i, min(1024, size * count - i)) for i in range(0, size * count, 1024))
    vals = [elf.scalar(raw[i:i + size], ty.target) for i in range(0, len(raw), size)]
    vals = vals[oldest:] + vals[:oldest]
    ch = []
    for label, what in (picks or {name: ""}).items():
        m = re.fullmatch(r"(?:bit\s*)?(\d+)", what.strip())
        k = re.fullmatch(r"every\s*(\d+)\s*(?:from\s*(\d+))?", what.strip())
        if m:
            c = Channel(label, "digital")
            for i, v in enumerate(vals):
                c.add(i / rate, int(v) >> int(m[1]) & 1)
        elif k or not what.strip():
            step, first = (int(k[1]), int(k[2] or 0)) if k else (1, 0)
            if step < 1:
                raise ValueError("'every' needs a number of 1 or more")
            c = Channel(label, "analog")
            for i in range(first, len(vals), step):
                c.add(i / rate, vals[i])
        else:
            raise ValueError(f"channels: {label} = {what!r} is not clear. Use \"bit 6\" for one pin of a port, \"every 2 from 1\" for interleaved "
                             "ADC channels, or \"\" for the plain values")
        ch.append(c)
    return Capture(ch, 0.0, len(vals) / rate, f"{name}, filled by the firmware at {hertz(rate)}")


# ---- from a file --------------------------------------------------------------------------

def from_file(path: Path, picks: dict[str, str], rate: float, start: float, end: float) -> Capture:
    if not path.is_file():
        raise ValueError(f"{path} does not exist")
    if path.stat().st_size > MAX_FILE:
        raise ValueError(f"{path.name} is over {MAX_FILE >> 20} MB. Export a shorter part.")
    with path.open(encoding="utf-8", errors="replace") as f:
        head = f.read(4096)
    if "\0" in head:
        raise ValueError(f"{path.name} is a binary file. Export the capture as VCD or CSV from the program that made it.")
    want = {v: k for k, v in picks.items()} if picks else None
    chans, t1 = (_vcd if "$timescale" in head or "$var" in head or "$date" in head else _csv)(path, want, rate)
    if want and (missing := [w for w in want if w not in {c.name for c in chans}]):
        raise ValueError(f"No channel named {', '.join(missing)}. The file has: {', '.join(c.name for c in chans)}")
    if want:
        chans = sorted((c for c in chans if c.name in want), key=lambda c: list(want).index(c.name))
        for c in chans:
            c.name = want[c.name]
    if len(chans) > 16:
        raise ValueError(f"{len(chans)} channels are too many to draw. Pick some with channels: {', '.join(c.name for c in chans[:40])}")
    chans = [c for c in chans if c.t]
    if not chans:
        raise ValueError(f"No signal data was found in {path.name}")
    t0 = min(c.t[0] for c in chans)
    lo, hi = max(start, t0), min(end, t1) if end else t1
    if hi <= lo:
        raise ValueError(f"The capture runs from {ms(t0)} to {ms(t1)}. The part you asked for is outside it.")
    for c in chans:
        a, b = bisect.bisect_right(c.t, lo) - 1, bisect.bisect_right(c.t, hi)
        c.t, c.v = c.t[max(a, 0):b], c.v[max(a, 0):b]
        if c.t and c.t[0] < lo and c.kind != "analog":
            c.t[0] = lo
    return Capture(chans, lo, hi, path.name)


def _vcd(path: Path, want, _rate) -> tuple[list[Channel], float]:
    scale, now, scope = 1e-9, 0, []
    by: dict[str, list[Channel]] = {}
    allc: list[Channel] = []
    with path.open(encoding="utf-8", errors="replace") as f:
        words: list[str] = []
        for line in f:
            words += line.split()
            if not words or words[-1] != "$end" and words[0] != "$enddefinitions":
                continue
            if words[0] == "$timescale":
                m = re.match(r"(\d+)\s*([munpf]?s)", "".join(words[1:-1]))
                if not m:
                    raise ValueError(f"{path.name}: can't read its $timescale")
                scale = int(m[1]) * {"s": 1, "ms": 1e-3, "us": 1e-6, "ns": 1e-9, "ps": 1e-12, "fs": 1e-15}[m[2]]
            elif words[0] == "$scope":
                scope.append(words[2])
            elif words[0] == "$upscope" and scope:
                scope.pop()
            elif words[0] == "$var":
                kind, width, code, name = words[1], int(words[2]), words[3], words[4]
                if any(c.name == name for c in allc):
                    name = ".".join(scope + [name])
                c = Channel(name, "analog" if kind == "real" else "digital" if width == 1 else "steps")
                allc.append(c)
                by.setdefault(code, []).append(c)
            elif words[0] == "$enddefinitions":
                break
            words = []
        for line in f:
            tok = line.split()
            i = 0
            while i < len(tok):  # sigrok puts a whole time step on one line
                w = tok[i]
                i += 1
                if w[0] == "#":
                    now = int(w[1:]) * scale
                elif w[0] in "01xXzZ" and w[1:] in by:
                    # Undriven and unknown levels are drawn as low; a pin has no third state to show.
                    for c in by[w[1:]]:
                        c.add(now, int(w[0] == "1"))
                elif w[0] in "bBrR" and i < len(tok):
                    for c in by.get(tok[i], ()):
                        c.add(now, float(w[1:]) if w[0] in "rR" else int(re.sub("[xXzZ]", "0", w[1:]), 2))
                    i += 1
    return allc, now


def _number(s: str) -> float | None:
    try:
        return float(s)
    except ValueError:
        return None


def _csv(path: Path, want, rate: float) -> tuple[list[Channel], float]:
    """Saleae ("Time [s],Channel 0"), sigrok (comments with ";"), and any other table with a time column or a known rate."""
    names, header, sr = None, None, rate
    with path.open(encoding="utf-8", errors="replace", newline="") as f:
        text = f.read(65536)
        body = [x for x in text.splitlines() if x.strip() and x[0] not in ";#"]
        if not body:
            raise ValueError(f"{path.name} holds no rows")
        sep = max(",;\t", key=lambda c: body[-2 if len(body) > 1 else -1].count(c))
        f.seek(0)
        rows, chans, prev, n, tcol, unit = csv.reader(f, delimiter=sep), [], None, 0, False, 1.0
        for row in rows:
            row = [x.strip() for x in row]
            if not row or not any(row):
                continue
            if row[0][:1] in ";#":
                line = ", ".join(row)
                if m := re.search(r"Channels \([\d/]+\): (.+)", line):
                    names = [x.strip() for x in m[1].split(",")]
                if (m := re.search(r"Samplerate: ([\d.]+) ?([kMG]?)Hz", line)) and not sr:
                    sr = float(m[1]) * {"": 1, "k": 1e3, "M": 1e6, "G": 1e9}[m[2]]
                continue
            nums = [_number(x) for x in row]
            if not chans:
                if len(nums) < 1 or any(x is None for x in nums[:2]):
                    header = row
                    continue
                head = header if header and len(header) == len(row) else [f"column {i + 1}" for i in range(len(row))]
                m = re.search(r"time|second|^t$|^x$|\[?\(?\b[munp]?s\b", head[0], re.I)
                tcol = bool(m) and len(row) > 1
                if not tcol and not sr:
                    raise ValueError(f"{path.name} has no time column that I recognise (first column: {head[0]!r}). Give sample_rate_hz.")
                low = head[0].lower()
                if tcol:
                    unit = next((k for w, k in (("nano", 1e-9), ("micro", 1e-6), ("milli", 1e-3)) if w in low), 0) or \
                        next((k for w, k in (("ns", 1e-9), ("us", 1e-6), ("µs", 1e-6), ("ms", 1e-3)) if re.search(rf"(^|[\s\[(_]){w}($|[\s\])])", low)), 1.0)
                labels = head[tcol:]
                if names and len(names) == len(labels):
                    labels = names
                chans = [Channel(x or f"column {i + 1}", "digital") for i, x in enumerate(labels)]
            at = nums[0] * unit if tcol and nums[0] is not None else n / sr if sr else None
            if at is None:
                continue
            if prev is not None and at < prev:
                raise ValueError(f"{path.name}: time runs backwards after row {n}. Is the first column really the time?")
            for c, v in zip(chans, nums[tcol:]):
                if v is None:
                    continue
                if c.kind == "digital" and v not in (0, 1):
                    c.kind = "analog"
                c.add(at, int(v) if c.kind == "digital" else v)
            prev, n = at, n + 1
    if not chans:
        raise ValueError(f"No rows of numbers were found in {path.name}")
    return chans, (prev or 0) + (0 if tcol else 1 / sr)


# ---- what stands out ----------------------------------------------------------------------

def pulses(c: Channel) -> list[tuple[float, float, int]]:
    """(start, length, level) of every pulse that has both its edges."""
    return [(c.t[i], c.t[i + 1] - c.t[i], c.v[i]) for i in range(1, len(c.t) - 1)]


def describe(cap: Capture) -> list[str]:
    out = []
    for c in cap.channels:
        quiet = cap.t1 - c.t[-1]
        still = f", last change at {ms(c.t[-1])}" + (f", then still for {span(quiet)}" if quiet > 0 else "") if len(c.t) > 1 else ""
        if c.kind == "analog":
            lo, hi = min(c.v), max(c.v)
            out.append(f"  {c.name}: {len(c.v)} samples, lowest {lo:g} at {ms(c.t[c.v.index(lo)])}, highest {hi:g} at {ms(c.t[c.v.index(hi)])}, "
                       f"average {statistics.fmean(c.v):.5g}")
        elif len(c.t) == 1:
            out.append(f"  {c.name}: {c.v[0]} all the time")
        elif c.kind == "digital":
            up = [t for t, v in zip(c.t[1:], c.v[1:]) if v]
            line = f"  {c.name}: {len(c.t) - 1} edges"
            if len(up) > 2:
                period = statistics.median(b - a for a, b in zip(up, up[1:]))
                line += f", rising every {span(period)} on average ({hertz(1 / period)})" if period else ""
            if p := pulses(c):
                s = min(p, key=lambda x: x[1])
                line += f", shortest {'high' if s[2] else 'low'} pulse {span(s[1])} at {ms(s[0])}"
            out.append(line + still)
        else:
            out.append(f"  {c.name}: {len(c.t) - 1} change{'s' if len(c.t) > 2 else ''}, from {c.v[0]} to {c.v[-1]}{still}")
        # When every other signal goes on and one stops, that moment is usually the one to look at.
        if c.kind != "analog" and len(c.t) > 4:
            usual = max(b - a for a, b in zip(c.t, c.t[1:]))
            if quiet > max(5 * usual, 5 * cap.gap, (cap.t1 - cap.t0) * 0.2):
                cap.events.append(Event(c.t[-1], f"{c.name} stops changing at {ms(c.t[-1])} and stays {c.v[-1]}. Until then it never waited longer than "
                                        f"{span(usual)}.", [c.name]))
    return out


def _named(cap: Capture, words: dict[str, str], *need: str) -> list[Channel]:
    by = {c.name: c for c in cap.channels}
    out = []
    for n in need:
        c = by.get(words.get(n, ""))
        if not c or c.kind != "digital":
            raise ValueError(f"decode needs {n}= and the name of a digital channel: {', '.join(c.name for c in cap.channels if c.kind == 'digital')}")
        out.append(c)
    return out


def decode(cap: Capture, spec: str) -> list[str]:
    kind, *rest = spec.split()
    words = dict(w.split("=", 1) for w in rest if "=" in w)
    if kind.lower() == "i2c":
        return _i2c(cap, *_named(cap, words, "scl", "sda"))
    if kind.lower() == "uart":
        return _uart(cap, *_named(cap, words, "rx"), float(words.get("baud", 0)))
    raise ValueError("decode is 'i2c scl=NAME sda=NAME' or 'uart rx=NAME baud=115200'")


def _i2c(cap: Capture, scl: Channel, sda: Channel) -> list[str]:
    out, frame, bits, began = [], None, [], 0.0
    both = [scl.name, sda.name]

    def close(t):
        nonlocal frame, bits
        if frame is not None and frame:
            addr, ack = frame[0]
            rw = "read" if addr & 1 else "write"
            data = " ".join(f"{b:02X}" for b, _ in frame[1:])
            line = f"at {ms(began)}: I2C {rw} {addr >> 1:#04x}"
            if not ack:
                out.append(line + ", NO ANSWER from that address")
                cap.events.append(Event(began, line + ", NO ANSWER from that address", both, t))
            else:
                # The controller itself ends a read by not acknowledging the last byte, so that one is normal.
                nak = next((i for i, (_, a) in enumerate(frame[1:]) if not a and not (addr & 1 and i == len(frame) - 2)), None)
                line += f", {len(frame) - 1} byte{'s' if len(frame) != 2 else ''}{': ' + data if data else ''}" + (f", byte {nak + 1} was REFUSED" if nak is not None else "")
                out.append(line)
                if nak is not None:
                    cap.events.append(Event(began, line, both, t))
        frame, bits = None, []

    c, d = scl.v[0], sda.v[0]
    i = j = 1
    while i < len(scl.t) or j < len(sda.t):
        t = min(scl.t[i] if i < len(scl.t) else float("inf"), sda.t[j] if j < len(sda.t) else float("inf"))
        c0, d0 = c, d
        if i < len(scl.t) and scl.t[i] == t:
            c, i = scl.v[i], i + 1
        if j < len(sda.t) and sda.t[j] == t:
            d, j = sda.v[j], j + 1
        if c0 and c and d != d0:  # SDA moves while SCL is high: start or stop
            close(t)
            if not d:
                frame, bits, began = [], [], t
        elif c and not c0 and frame is not None:
            bits.append(d)
            if len(bits) == 9:
                frame.append((int("".join(map(str, bits[:8])), 2), not bits[8]))
                bits = []
    if frame is not None:
        n = len(bits)
        close(cap.t1)
        t = max(scl.t[-1], sda.t[-1])
        text = (f"I2C stops at {ms(t)} in the middle of a transfer{f', after {n} of 9 bits' if n else ''}: SCL stays {'high' if c else 'LOW'} and "
                f"SDA stays {'high' if d else 'LOW'}")
        out.append(text)
        cap.events.append(Event(t, text, both))
    elif not (c and d):
        t = max(scl.t[-1], sda.t[-1])
        cap.events.append(Event(t, f"The I2C bus is not free after the last transfer at {ms(t)}: SCL is {'high' if c else 'LOW'}, SDA is {'high' if d else 'LOW'}", both))
    return out or ["No I2C transfer was found. Are SCL and SDA the right way round?"]


def _uart(cap: Capture, rx: Channel, baud: float) -> list[str]:
    p = sorted(x[1] for x in pulses(rx))
    if not p:
        return [f"{rx.name} never changes, so there is no UART traffic in this capture"]
    # The shortest pulses are one bit long. Take the middle of that group, so that one glitch doesn't decide.
    one = [x for x in p if x < 1.4 * p[len(p) // 20]]
    seen = 1 / statistics.median(one)
    near = min((1200, 2400, 4800, 9600, 19200, 38400, 57600, 115200, 230400, 460800, 500000, 921600, 1000000, 2000000), key=lambda b: abs(b / seen - 1))
    out = [f"Shortest bits on {rx.name} are {span(1 / seen)} long, which is {seen:.0f} baud" + (f" (close to {near})" if abs(near / seen - 1) < 0.04 else "")]
    if not baud:
        baud = near if abs(near / seen - 1) < 0.04 else seen
    elif abs(seen / baud - 1) > 0.04:
        text = f"The line runs at {seen:.0f} baud, not {baud:.0f}: {abs(seen / baud - 1) * 100:.0f}% off, first bit at {ms(rx.t[1] if len(rx.t) > 1 else 0)}"
        out.append(text)
        cap.events.append(Event(rx.t[1], text, [rx.name], rx.t[1] + 10 / seen))
    bit, t, got, bad, n = 1 / baud, None, [], 0, 1
    while n < len(rx.t):
        if rx.v[n] or t is not None and rx.t[n] < t:
            n += 1
            continue
        s = rx.t[n]
        if s + 9.5 * bit > cap.t1:
            break
        byte = sum(rx.at(s + (1.5 + k) * bit) << k for k in range(8))
        if not rx.at(s + 9.5 * bit):
            bad += 1
            text = f"at {ms(s)}: UART byte without a stop bit (framing error)"
            if bad <= 5:
                out.append(text)
                cap.events.append(Event(s, text, [rx.name], s + 10 * bit))
        got.append((s, byte))
        t = s + 9.4 * bit
        n += 1
    txt = "".join(chr(b) if 32 <= b < 127 else "\\n" if b == 10 else "\\r" if b == 13 else f"\\x{b:02x}" for _, b in got[:400])
    out.append(f"{len(got)} bytes at {baud:.0f} baud, 8 data bits, no parity, {bad} framing errors: {txt}")
    return out


def report(cap: Capture, spec: str = "", most: int = 40) -> str:
    out = [f"{ms(cap.t1 - cap.t0)[:-3]} ms of {len(cap.channels)} signal{'s' if len(cap.channels) > 1 else ''}. Source: {cap.source}."] + describe(cap)
    if spec:
        before = len(cap.events)
        lines = decode(cap, spec)
        used = {w.split("=", 1)[1] for w in spec.split() if "=" in w}
        # A bus that falls silent after its last transfer is normal. The decoder reports it when it isn't.
        cap.events[:before] = [e for e in cap.events[:before] if not used & set(e.channels)]
        bad = [x for x in lines if re.search("NO ANSWER|REFUSED|stops|framing|not ", x)]
        out += [f"Decoded ({spec}):"] + [f"  {x}" for x in (lines if len(lines) <= most else lines[:15] + [f"… {len(lines)} in all. The ones with errors:"] + bad[:most])]
    for c in cap.channels:  # a state machine or a slow counter: list what it did
        if c.kind in ("state", "steps") and 1 < len(c.t) <= 30:
            out.append(f"{c.name}: " + "; ".join(f"at {ms(t)}: {v}" for t, v in zip(c.t, c.v)))
    cap.events.sort(key=lambda e: e.t0)
    if cap.events:
        out += ["Stands out:"] + [f"  - {e.text}" for e in cap.events[:20]]
    return "\n".join(out)
