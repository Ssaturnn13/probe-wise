"""Call chains for cores other than Cortex-M.

With call frame information (.debug_frame, which GCC writes when building with -g) the chain is exact. Without it, the stack is
searched for return addresses, and each is checked against the call instruction before it.
"""
from __future__ import annotations

import bisect
import struct

from . import insn
from .elf import Elf


class Cfi:
    """Rules for finding the caller's registers at each address."""

    def __init__(self, elf: Elf):
        self.fdes = []
        d = elf.dwarf
        if not d:
            return
        from elftools.dwarf.callframe import FDE
        found = []
        if d.has_CFI():
            found += d.CFI_entries()
        if d.has_EH_CFI():
            found += d.EH_CFI_entries()
        self.fdes = sorted(((e["initial_location"], e["address_range"], e) for e in found if isinstance(e, FDE) and e["address_range"]),
                           key=lambda x: x[0])
        self.starts = [f[0] for f in self.fdes]

    def row(self, pc: int):
        i = bisect.bisect_right(self.starts, pc) - 1 if self.fdes else -1
        if i < 0 or pc >= self.fdes[i][0] + self.fdes[i][1]:
            return None
        fde = self.fdes[i][2]
        best = None
        for r in fde.get_decoded().table:
            if r["pc"] <= pc:
                best = r
        return (best, fde.cie["return_address_register"]) if best else None


def cfi(elf: Elf) -> Cfi:
    if not hasattr(elf, "_cfi"):
        elf._cfi = Cfi(elf)
    return elf._cfi


def chain(read, elf: Elf, regs: dict[int, int], pc: int, limit: int = 12, sp_reg: int = 2, traps: dict[int, int] | None = None) -> list[tuple[int, bool]]:
    """Follow the frames up from pc. Returns (address, exact), where exact means the instruction itself rather than the one after a call.

    regs maps DWARF register numbers to values. traps maps the start of each trap handler to the address it interrupted.
    """
    out, regs, exact = [(pc, True)], dict(regs), True
    table = cfi(elf)
    while len(out) < limit:
        found = table.row(pc if exact else pc - 1)
        if not found:
            break
        row, ra = found
        rule = row["cfa"]
        if rule.reg not in regs or rule.expr is not None:
            break
        cfa = (regs[rule.reg] + rule.offset) & 0xFFFFFFFF
        new = dict(regs)
        try:
            for n, r in row.items():
                if isinstance(n, int):
                    if r.type == "OFFSET":
                        new[n] = struct.unpack("<I", read((cfa + r.arg) & 0xFFFFFFFF, 4))[0]
                    elif r.type == "UNDEFINED":
                        new.pop(n, None)
                    elif r.type == "REGISTER" and r.arg in regs:
                        new[n] = regs[r.arg]
        except Exception:
            break
        new[sp_reg] = cfa
        f = elf.function_at(pc if exact else pc - 1)
        if traps and f and f[0] in traps:
            nxt, exact = traps[f[0]], True
        elif ra in new and (exact or ra in row):  # a function that made a call without saving RA never returns: the chain ends
            nxt, exact = new[ra], False
        else:
            break
        if not elf.function_at(nxt if exact else nxt - 1) or not (exact or insn.call_before(elf.machine, elf.code, nxt)[0]):
            break
        out.append((nxt, exact))
        regs, pc = new, nxt
    return out


def scan(elf: Elf, pc: int, words: list[int], limit: int = 12) -> list[tuple[int, bool]]:
    """Return addresses among words (the return register first, then the stack upwards) that form a believable chain."""
    out = [(pc, True)]
    f = elf.function_at(pc)
    inner = f[2] if f else None
    for w in words:
        if len(out) >= limit:
            break
        if not w or not elf.function_at(w - 1):
            continue
        ok, to = insn.call_before(elf.machine, elf.code, w)
        if not ok:
            continue
        callee = elf.function_at(to) if to is not None else None
        if to is not None and not callee:
            continue
        # A tail call replaces the callee's frame, so also accept a callee that leads to the function above.
        if callee and inner and callee[2] != inner and inner not in elf.calls_from(callee[2]):
            continue
        out.append((w, False))
        inner = elf.function_at(w - 1)[2]
    return out


def show(elf: Elf, frames: list[tuple[int, bool]]) -> list[str]:
    out = []
    for a, exact in frames:
        w = elf.where(a if exact else a - insn.BEFORE[elf.machine][1])
        out.append(f"{a:#010x} {f'{a:#x} (the chip ROM, or code outside this image)' if w.startswith('0x') else w}")
    return out
