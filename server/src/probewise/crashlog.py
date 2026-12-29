"""Decode a crash that the firmware printed on its serial port."""
from __future__ import annotations

import hashlib
import re
import struct

from .arch import RV_NAMES, Arch
from .elf import Elf
from .svd import Svd

_HEX = r"0x([0-9a-fA-F]{6,8})"


class _Dump:
    """The stack memory that was printed, readable like a target's."""

    def __init__(self, text: str):
        self.words: dict[int, int] = {}
        for m in re.finditer(r"(?m)^.*?\b([0-9a-fA-F]{8}): ((?:0x[0-9a-fA-F]{8}\s*)+)$", text):
            for i, w in enumerate(m[2].split()):
                self.words[int(m[1], 16) + 4 * i] = int(w, 16)

    def read(self, addr: int, length: int) -> bytes:
        if any(a not in self.words for a in range(addr & ~3, addr + length, 4)):
            raise ValueError(f"{addr:#x} was not printed")
        raw = b"".join(struct.pack("<I", self.words[a]) for a in range(addr & ~3, addr + length, 4))
        return raw[addr & 3:][:length]


def decode(text: str, elf: Elf, arch: Arch, svd: Svd | None) -> str:
    text = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", text).replace("\r", "")
    out = []
    crashes = [m.start() for m in re.finditer(r"Guru Meditation Error|abort\(\) was called at|assert failed:|Debug exception reason", text)]
    if len(crashes) > 1:
        out.append(f"The log holds {len(crashes)} crashes. This is the last one.")
    if crashes:
        # An assert or abort line comes just before the panic it causes.
        start = next((c for c in reversed(crashes) if text[c:].count("\n") > 3), crashes[-1])
        text = text[start:]
        out.append(text.split("\n", 1)[0].strip())
    if m := re.search(r"ELF file SHA256:\s*([0-9a-fA-F]{7,64})", text):
        if hashlib.sha256(elf.path.read_bytes()).hexdigest().startswith(m[1].lower()):
            out.append(f"{elf.path.name} is the image that crashed (its checksum matches the log).")
        else:
            out.append(f"WARNING: {elf.path.name} is NOT the image that crashed: the log names checksum {m[1]}. The lines below are probably wrong. "
                       "Find the ELF of that build.")
    regs = {k.upper(): int(v, 16) for k, v in re.findall(rf"\b([A-Za-z][A-Za-z0-9/]*)\s*: ?{_HEX}", text)}
    chains = 0
    if arch.machine == "xtensa":
        if "EXCCAUSE" in regs and "abort()" not in "".join(out):
            out += arch._explain(regs["EXCCAUSE"], regs.get("EXCVADDR", 0), elf, svd)
        for m in re.finditer(r"Backtrace: ?((?:0x[0-9a-fA-F]+:0x[0-9a-fA-F]+ ?)+)(.*)", text):
            chains += 1
            out.append("Call chain:" if chains == 1 else "Another core or task:")
            # The log has already moved each address back to its call instruction.
            for a, _ in re.findall(rf"{_HEX}:{_HEX}", m[1]):
                w = elf.where(int(a, 16))
                out.append(f"  0x{a} {'in the chip ROM or outside this image' if w.startswith('0x') else w}")
            if "CORRUPT" in m[2]:
                out.append("  The chain ends in a corrupted stack: suspect an overflow of this task's stack, or a buffer overrun on it.")
    elif arch.machine == "riscv" and "MEPC" in regs:
        if regs.get("MCAUSE", 1 << 31) < 1 << 31 and "abort()" not in "".join(out):
            out += arch._explain(regs["MCAUSE"], regs.get("MTVAL"), elf, svd)
        dump = _Dump(text)
        have = {i: regs[k] for i, n in enumerate(RV_NAMES) if (k := next((x for x in (n.upper(), "S0/FP" if n == "s0" else "") if x in regs), None))}
        frames = arch._chain(dump, elf, have, regs["MEPC"])
        chains = 1
        out += ["Call chain:"] + ["  " + x for x in frames]
        if len(frames) < 2:
            out.append("  The rest needs the stack memory that ESP-IDF prints below the registers. Include it.")
    if not chains:
        seen: list[int] = []
        for h in re.findall(r"\b(?:0x)?([0-9a-fA-F]{8})\b", text):
            a = int(h, 16)
            if a not in seen and elf.function_at(a) and a > 0x100:
                seen.append(a)
        out.append("Code addresses in this log, in the order they appear:" if seen else
                   f"No address in this log falls inside {elf.path.name}. Is it the image that crashed?")
        out += [f"  {a:#010x} {elf.where(a)}" for a in seen[:40]]
        if seen:
            out.append("A return address points just after the call, so its line can be the one below.")
    return "\n".join(out)


