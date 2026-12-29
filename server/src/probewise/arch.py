"""What differs between CPU architectures: registers, traps, interrupts, call chains, where RAM is.

Everything else (variables, RTOS lists, manuals, SVD registers) is shared. Cortex-M's own logic is in cortexm.py.
"""
from __future__ import annotations

import re
import struct

from . import cortexm, unwind
from .backends import CORE_REGS, SPECIAL_REGS, Target
from .elf import Elf
from .rsp import RV_NAMES
from .svd import Svd


def describe(a: int, elf: Elf | None, svd: Svd | None) -> str:
    """What lives at a faulting address."""
    if a < 0x400:
        return " (close to zero: almost certainly a NULL pointer plus a member offset)"
    r = svd.at(a) if svd else None
    if r:
        return f" ({r.full_name}: check that this peripheral has a clock and is out of reset)"
    w = elf.where(a) if elf else "0x"
    return "" if w.startswith("0x") else f" ({w})"


class Arch:
    machine = ""
    label = ""
    core_regs: list[str] = []
    special_regs: list[str] = []
    ram: tuple[tuple[int, int], ...] = ()
    irq_stack_cost = 0  # bytes an interrupt pushes on the stack of the task it interrupts

    def __init__(self, chip: str = ""):
        self.chip = chip.upper()

    def is_ram(self, a: int) -> bool:
        return any(lo <= a < hi for lo, hi in self.ram)

    def identify(self, t: Target) -> str:
        return self.label

    def fault_report(self, t: Target, elf: Elf | None, svd: Svd | None) -> str:
        raise NotImplementedError

    def irq_report(self, t: Target, elf: Elf | None, svd: Svd | None) -> str:
        raise NotImplementedError

    def here(self, t: Target, elf: Elf | None) -> list[str]:
        """The call chain of the selected core, which must be halted."""
        raise NotImplementedError

    def task_where(self, t, elf: Elf, sp: int, stack_end: int | None) -> list[str]:
        """The call chain of a FreeRTOS task that is switched out, from the registers saved on its stack."""
        return []

    def zephyr_where(self, t, elf: Elf, get, end: int | None) -> tuple[int, list[str]]:
        """(saved stack pointer, call chain) of a Zephyr thread. get('callee_saved', 'sp') reads from its k_thread."""
        return 0, []

    def mode(self, t: Target, svd: Svd | None) -> str:
        return ""

    def _scan(self, t, elf: Elf, pc: int, ret: int, sp: int, stack_end: int | None = None) -> list[tuple[int, bool]]:
        words = [ret]
        if self.is_ram(sp):
            size = 1024 if stack_end is None else max(0, min(1024, (stack_end - sp) & ~3))
            for n in (size, 128, 32):
                try:
                    words += [w for (w,) in struct.iter_unpack("<I", t.read(sp & ~3, min(n, size)))] if size else []
                    break
                except Exception:
                    continue
        return unwind.scan(elf, pc, words)


# ---- Arm Cortex-M -------------------------------------------------------------------------

class Arm(Arch):
    machine, label = "arm", "Arm Cortex-M"
    core_regs, special_regs = CORE_REGS, SPECIAL_REGS
    ram = ((0x10000000, 0x10100000), (0x20000000, 0x40000000))
    irq_stack_cost = 104

    def fault_report(self, t, elf, svd):
        return cortexm.fault_report(t, elf, svd)

    def irq_report(self, t, elf, svd):
        return cortexm.irq_report(t, elf, svd)

    def here(self, t, elf):
        return cortexm.backtrace(t, elf, t.reg("pc"), t.reg("lr"), t.reg("sp"))

    def task_where(self, t, elf, sp, stack_end):
        f = cortexm._frame(t, sp, elf, scan=True)
        if not f:
            return []
        addr, r = f
        after = addr + 32 + (4 if r[7] & 0x200 else 0)
        return [x.split(" ", 1)[1] for x in cortexm.backtrace(t, elf, r[6], r[5], after, 8, stack_end)]

    def zephyr_where(self, t, elf, get, end):
        sp = get("callee_saved", "psp")
        return sp, self.task_where(t, elf, sp, end) if sp else []

    def mode(self, t, svd):
        lr = t.reg("lr")
        return f"Mode: {cortexm.exception_name(t.reg('xpsr') & 0x1FF, svd)}" + (". LR holds EXC_RETURN" if lr >= 0xE0000000 else "")


# ---- ESP-IDF, the same on Xtensa and RISC-V -----------------------------------------------

def _esp_interrupts(t: Target, elf: Elf, svd: Svd | None, levels) -> list[str]:
    """Interrupts handed out by esp_intr_alloc, from the driver's own list."""
    try:
        node = elf._word(t.read, elf.variable("vector_desc_head")[0])
        ty = elf.type_named("vector_desc_t")
        shared_ty = elf.type_named("shared_vector_desc_t")
    except KeyError:
        return ["The image has no ESP-IDF interrupt list (vector_desc_head)."]
    if not ty or not shared_ty:
        return ["ESP-IDF's interrupt list has no type information in this image."]

    def get(base, typ, name):
        off, mt, bits = typ.members[name]
        return elf.scalar(t.read(base + off, mt.size), mt, bits)

    def source(n: int) -> str:
        try:
            addr, names = elf.variable("esp_isr_names")
            if 0 <= n < names.count:
                return elf.cstring(elf._word(t.read, addr + 4 * n), t.read) or f"source {n}"
        except Exception:
            pass
        return {-1: "timer 0 (internal)", -2: "timer 1 (internal)", -3: "timer 2 (internal)", -4: "software 0 (internal)",
                -5: "software 1 (internal)", -6: "profiling (internal)"}.get(n, f"source {n}")

    rows, seen = [], set()
    while node and node not in seen and len(seen) < 128:
        seen.add(node)
        flags = get(node, ty, "flags")
        n, cpu = get(node, ty, "intno"), get(node, ty, "cpu")
        lvl = levels(cpu, n)
        head = f"  core {cpu} int {n}{f' level {lvl}' if lvl is not None else ''}: "
        if flags & 4:  # shared
            s = get(node, ty, "shared_vec_info")
            while s and s not in seen:
                seen.add(s)
                rows.append((cpu, n, f"{head}{source(get(s, shared_ty, 'source'))} (shared{', disabled' if get(s, shared_ty, 'disabled') else ''})"
                                     f" -> {elf.where(get(s, shared_ty, 'isr'))}"))
                s = get(s, shared_ty, "next")
        elif flags & 8:
            rows.append((cpu, n, head + source(get(node, ty, "source"))))
        node = get(node, ty, "next")
    return ["Interrupts allocated through ESP-IDF:"] + ([r for *_, r in sorted(rows)] or ["  none"])


def _esp_frames(t: Target, elf: Elf | None) -> list[tuple[int, int]]:
    """(core, address of the saved registers) for each core that ESP-IDF's panic handler has recorded."""
    if not elf or "g_exc_frames" not in elf.symbols:
        return []
    a, size, _ = elf.symbols["g_exc_frames"]
    return [(i, f) for i, (f,) in enumerate(struct.iter_unpack("<I", t.read(a, size or 4))) if f]


def _esp_abort(t: Target, elf: Elf) -> str:
    if "g_panic_abort_details" in elf.symbols and "g_panic_abort" in elf.symbols and t.read(elf.symbols["g_panic_abort"][0], 1) != b"\0":
        s = elf.cstring(elf._word(t.read, elf.symbols["g_panic_abort_details"][0]), t.read, 200)
        return f"The firmware stopped itself: {s or 'abort() was called'}"
    return ""


def _by_core(t: Target, fn) -> list[str]:
    out = []
    for i, c in enumerate(t.cores()):
        t.select(c)
        out += fn(i, f"core {i}" if len(t.cores()) > 1 else "CPU")
    t.select(t.cores()[0])
    return out


# ---- RISC-V -------------------------------------------------------------------------------

RV_CAUSES = {
    0: "the instruction address was misaligned: a corrupted function pointer or return address",
    1: "an instruction fetch failed: the PC went to an address with no code, usually a bad function pointer or return address",
    2: "an illegal instruction: the PC is in data, the flash holds something other than the firmware, or this core lacks an extension (F, D, C) "
       "that the code was built for",
    3: "a breakpoint instruction (ebreak)",
    4: "a load from a misaligned address",
    5: "a load from an address that nothing answers, or that memory protection (PMP) forbids",
    6: "a store to a misaligned address",
    7: "a store to an address that nothing answers, or that memory protection (PMP) forbids",
    8: "an environment call from user mode", 11: "an environment call (ecall), which RTOS ports use for a task switch",
    12: "an instruction page fault", 13: "a load page fault", 15: "a store page fault",
}
RV_NORMAL = {3, 8, 9, 11}
RV_INTS = {3: "machine software", 7: "machine timer", 11: "machine external"}
# FreeRTOS's own RISC-V port: word offsets on the stack of a switched-out task. Word 0 is the PC.
_FR_FRAME = {1: 1, **{r: r - 3 for r in range(5, 32)}}
VENDORS = {0x612: "Espressif", 0x489: "SiFive", 0x31E: "Andes", 0x5B7: "T-Head"}


class RiscV(Arch):
    machine, label = "riscv", "RISC-V (RV32)"
    core_regs = ["pc", *RV_NAMES[1:]]
    special_regs = ["mstatus", "mcause", "mepc", "mtval", "mtvec", "mie", "mip"]
    # Vendors differ, so this is the union: GD32V, CH32V, RP2350, FE310, ESP32-C/H/P. It only steers caching and stack checks.
    ram = ((0x20000000, 0x40000000), (0x40800000, 0x40900000), (0x4FF00000, 0x50000000), (0x80000000, 0xA0000000))
    irq_stack_cost = 160

    def csr(self, t: Target, name: str) -> int | None:
        try:
            return t.reg(name)
        except Exception:
            return None

    def identify(self, t):
        if t.state() != "halted":
            return self.label
        misa, vendor = self.csr(t, "misa"), self.csr(t, "mvendorid")
        ext = "".join(chr(97 + i) for i in range(26) if misa >> i & 1) if misa else ""
        ext = "".join(c for c in "iemafdcbv" if c in ext)
        return f"RISC-V RV32{ext}" + (f", vendor {VENDORS.get(vendor, hex(vendor))}" if vendor else "")

    def _regs(self, t: Target) -> dict[int, int]:
        out = {0: 0}
        for i, n in enumerate(RV_NAMES[1:], 1):
            try:
                out[i] = t.reg(n)
            except Exception:
                if i < 16:
                    raise
                break  # RV32E cores have 16 registers
        return out

    def _chain(self, t, elf: Elf, regs: dict[int, int], pc: int, end=None, traps=None) -> list[str]:
        frames = unwind.chain(t.read, elf, regs, pc, traps=traps)
        if len(frames) == 1 and not (elf.function_at(pc) and unwind.cfi(elf).row(pc)):
            frames = self._scan(t, elf, pc, regs.get(1, 0), regs.get(2, 0), end)
        return unwind.show(elf, frames)

    def _handler(self, t, elf: Elf) -> dict[int, int]:
        """{start of the trap handler: address it interrupted}"""
        mtvec, mepc = self.csr(t, "mtvec"), self.csr(t, "mepc")
        f = elf.function_at(mtvec & ~3) if mtvec else None
        return {f[0]: mepc} if f and mepc else {}

    def here(self, t, elf):
        pc = t.reg("pc")
        if elf is None:
            return [f"PC {pc:#010x}", f"RA {t.reg('ra'):#010x} (set `elf` in the board profile to see function names)"]
        return self._chain(t, elf, self._regs(t), pc, traps=self._handler(t, elf))

    def _esp_frame(self, t, elf: Elf, a: int) -> dict[str, int] | None:
        ty = elf.type_named("RvExcFrame") if elf.dwarf else None
        if not ty:
            return None
        raw = t.read(a, ty.size)
        return {k: struct.unpack_from("<I", raw, o)[0] for k, (o, _, _) in ty.members.items()}

    def _saved(self, t, elf: Elf, sp: int) -> tuple[int, dict[int, int]] | None:
        """(pc, registers) of a switched-out FreeRTOS task."""
        if "pxCurrentTCBs" in elf.symbols and (f := self._esp_frame(t, elf, sp)):
            regs = {i: f[n] for i, n in enumerate(RV_NAMES) if n in f}
            if not sp < regs.get(2, 0) <= sp + 1024:
                regs[2] = sp + elf.type_named("RvExcFrame").size
            return f["mepc"], regs
        # Ports with extra registers (FPU, vendor extensions) store those below the common part, so look a little way up for it.
        words = struct.unpack("<80I", t.read(sp, 320))
        for k in range(0, 48):
            f = elf.function_at(words[k])
            if f and (words[k + 1] == 0 or elf.function_at(words[k + 1])) and words[k + 30] & 0x1800:  # MPP: came from machine mode
                regs = {r: words[k + o] for r, o in _FR_FRAME.items()}
                regs[2] = sp + (k + 31) * 4
                return words[k], regs
        return None

    def task_where(self, t, elf, sp, stack_end):
        got = self._saved(t, elf, sp)
        return [x.split(" ", 1)[1] for x in self._chain(t, elf, got[1], got[0], stack_end)[:8]] if got else []

    def zephyr_where(self, t, elf, get, end):
        sp = get("callee_saved", "sp")
        regs = {2: sp}
        for i, n in enumerate(RV_NAMES):
            if n == "ra" or n[0] == "s" and n != "sp":
                try:
                    regs[i] = get("callee_saved", n)
                except KeyError:
                    pass
        pc = regs.get(1, 0)
        if not sp or not elf.function_at(pc - 1):
            return sp, []
        frames = unwind.chain(t.read, elf, regs, pc, 8)
        return sp, [x.split(" ", 1)[1] for x in unwind.show(elf, [(a, e and i > 0) for i, (a, e) in enumerate(frames)])]

    def mode(self, t, svd):
        m = self.csr(t, "mstatus")
        return "" if m is None else f"Interrupts are {'on' if m & 8 else 'OFF'} (mstatus.MIE)"

    def _explain(self, cause: int, tval: int | None, elf, svd) -> list[str]:
        out = [f"mcause={cause:#x}: {RV_CAUSES.get(cause & 0xFFF, 'a cause this core defines itself. Look it up in the manual')}."]
        if tval is not None and cause & 0xFFF in (0, 1, 4, 5, 6, 7, 12, 13, 15):
            out.append(f"  Address: mtval={tval:#010x}{describe(tval, elf, svd)}" + (". Some cores always leave mtval at 0" if not tval else ""))
        return out

    def fault_report(self, t, elf, svd):
        panics = _esp_frames(t, elf)
        out = []
        for core, a in panics:
            f = self._esp_frame(t, elf, a)
            if not f:
                continue
            out.append(f"ESP-IDF's panic handler has run on core {core}.")
            out.append(_esp_abort(t, elf))
            if f["mcause"] < 1 << 31:
                out += self._explain(f["mcause"], f["mtval"], elf, svd)
            out.append("Registers when it happened:")
            names = ["mepc", "ra", "sp", *(f"a{i}" for i in range(8))]
            out.append("  " + " ".join(f"{n}={f[n]:#010x}" for n in names))
            out += ["Where it was:"] + ["  " + x for x in self._chain(t, elf, {i: f[n] for i, n in enumerate(RV_NAMES) if n in f}, f["mepc"])]
        if out:
            return "\n".join(x for x in out if x)

        def core(i: int, who: str) -> list[str]:
            cause = self.csr(t, "mcause")
            if cause is None:
                return [f"{who}: this GDB server does not expose the trap registers (mcause, mepc)."] + ["  " + x for x in self.here(t, elf)]
            r = []
            chain = self.here(t, elf)
            if cause >> 31 or cause & 0xFFF in RV_NORMAL or not (cause or self.csr(t, "mepc")):
                r.append(f"{who} shows no crash: its last trap was "
                         + ("none" if not cause else f"interrupt {cause & 0xFFF} ({RV_INTS.get(cause & 0xFFF, 'platform interrupt')})" if cause >> 31
                            else RV_CAUSES[cause & 0xFFF]) + ".")
            else:
                mepc = self.csr(t, "mepc")
                r.append(f"{who} took an exception.")
                r += self._explain(cause, self.csr(t, "mtval"), elf, svd)
                r.append(f"  At: mepc={mepc:#010x}{f' {elf.where(mepc)}' if elf else ''}")
                r.append("  These registers keep the last trap until the next one, so if the CPU has carried on, this may be old.")
                if elf and not any(x.startswith(f"{mepc:#010x}") for x in chain) and "pxCurrentTCB" in elf.symbols:
                    tcb = elf._word(t.read, elf.symbols["pxCurrentTCB"][0])
                    got = self._saved(t, elf, elf._word(t.read, tcb)) if tcb else None
                    if got and got[0] in (mepc, mepc + 4):  # the port saves the address after the instruction
                        r.append("  Registers when it happened: " + " ".join(f"{RV_NAMES[n]}={got[1][n]:#010x}" for n in (1, 2, 10, 11, 12, 13)))
                        r += ["Where it was:"] + ["  " + x for x in self._chain(t, elf, got[1], mepc)]
            return r + [f"Where {who} is now:"] + ["  " + x for x in chain]
        return "\n".join(_by_core(t, core))

    def irq_report(self, t, elf, svd):
        esp = bool(elf) and "vector_desc_head" in elf.symbols

        def core(i: int, who: str) -> list[str]:
            names = ("mstatus", "mtvec") if esp else ("mstatus", "mie", "mip", "mtvec")  # Espressif replaced mie and mip with its own registers
            v = {n: self.csr(t, n) for n in names}
            if None in v.values():
                return [f"{who}: this GDB server does not expose the interrupt registers."]
            vec = v["mtvec"]
            r = [f"{who}: interrupts {'on' if v['mstatus'] & 8 else 'OFF (mstatus.MIE=0: normal inside a handler or critical section)'}. "
                 f"Trap handler {elf.where(vec & ~3) if elf else hex(vec & ~3)} (mtvec mode {['direct', 'vectored', 'mode 2', 'CLIC'][vec & 3]})."]
            for b in () if esp else range(32):
                en, pend = v["mie"] >> b & 1, v["mip"] >> b & 1
                if en or pend:
                    r.append(f"  int {b}{f' ({RV_INTS[b]})' if b in RV_INTS else ''}: {'enabled' if en else 'NOT enabled'}{', PENDING' if pend else ''}")
            return r

        if t.state() != "halted":
            with t.paused():
                return self.irq_report(t, elf, svd)
        out = _by_core(t, core)
        if esp:
            out += _esp_interrupts(t, elf, svd, self._esp_levels(t, svd))
        else:
            out += self._plic(t, svd)
        return "\n".join(out)

    @staticmethod
    def _esp_levels(t, svd):
        def level(cpu: int, n: int) -> int | None:
            if svd and "INTERRUPT_CORE0" in svd.peripherals and cpu == 0:
                r = svd.peripherals["INTERRUPT_CORE0"].registers.get(f"CPU_INT_PRI_{n}")
                if r:
                    return t.u32(r.address) & 15
            return None
        return level

    def _plic(self, t, svd) -> list[str]:
        per = next((p for n, p in svd.peripherals.items() if re.fullmatch(r"PLIC\d?", n.upper())), None) if svd else None
        if svd and per is None:
            other = [n for n in svd.peripherals if re.search(r"CLIC|PFIC|INTC|INTMTX|XH3IRQ", n.upper())]
            return [f"This chip has its own interrupt controller ({', '.join(other[:4]) or 'not named in the SVD'}): read it with reg_read, and look up its layout "
                    "in the manual."]
        base = per.base if per else 0x0C000000
        try:
            en = struct.unpack("<32I", t.read(base + 0x2000, 128))
            pend = struct.unpack("<32I", t.read(base + 0x1000, 128))
            floor = t.u32(base + 0x200000)
        except Exception:
            return ["No PLIC answers at its usual address. Set `svd` in the board profile to find this chip's interrupt controller."]
        out = [f"PLIC at {base:#010x}, first hart: only priorities above {floor} get through. Higher number = more urgent, and 0 = never."]
        for n in range(1, 1024):
            is_en, is_pend = en[n // 32] >> n % 32 & 1, pend[n // 32] >> n % 32 & 1
            if is_en or is_pend:
                prio = t.u32(base + 4 * n)
                name = f" ({svd.interrupts[n]})" if svd and n in svd.interrupts else ""
                out.append(f"  source {n}{name}: priority {prio}, {'enabled' if is_en else 'NOT enabled'}{', PENDING' if is_pend else ''}"
                           + (". It can't fire at this priority" if is_en and prio <= floor else ""))
        return out + (["  no source is enabled or pending"] if len(out) == 1 else [])


# ---- Xtensa (ESP32, ESP32-S2, ESP32-S3) ---------------------------------------------------

XT_CAUSES = {
    0: ("IllegalInstruction", "the PC is in data, or the stack or a function pointer was corrupted. FreeRTOS tasks must never return: that ends here too"),
    2: ("InstructionFetchError", "code was fetched from an address that has none"),
    3: ("LoadStoreError", "an access of the wrong width or alignment for this memory. Instruction RAM only allows aligned 32-bit accesses"),
    5: ("Alloca", "a stack adjustment that the window handler should have dealt with"),
    6: ("IntegerDivideByZero", "a division by zero"),
    8: ("Privileged", "a privileged instruction in user mode"),
    9: ("LoadStoreAlignment", "a misaligned load or store"),
    16: ("InstTLBMiss", "code was fetched from an unmapped address"),
    20: ("InstFetchProhibited", "the CPU jumped to an address that can't hold code: a bad function pointer or return address"),
    24: ("LoadStoreTLBMiss", "data was accessed at an unmapped address"),
    28: ("LoadProhibited", "a load from an invalid address"),
    29: ("StoreProhibited", "a store to an invalid address, or to read-only memory"),
    **{32 + i: (f"Coprocessor{i}Disabled", "a floating-point or vector instruction in an interrupt handler, or before the coprocessor was enabled") for i in range(8)},
}
# Interrupt levels, wired the same way in all three chips (core-isa.h).
XT_LEVELS = [1] * 11 + [3, 1, 1, 7, 3, 5, 1, 1, 2, 2, 2, 3, 3, 4, 4, 5, 3, 4, 3, 4, 5]
XT_INTERNAL = {6: "timer 0", 7: "software 0", 11: "profiling", 14: "NMI", 15: "timer 1", 16: "timer 2", 29: "software 1"}


class Xtensa(Arch):
    machine, label = "xtensa", "Xtensa"
    core_regs = ["pc", *(f"a{i}" for i in range(16))]
    special_regs = ["ps", "exccause", "excvaddr", "epc1", "windowbase", "windowstart", "intenable", "interrupt"]
    ram = ((0x3F800000, 0x3FC00000), (0x3FC80000, 0x3FF00000), (0x3FFAE000, 0x40000000))
    irq_stack_cost = 256

    def identify(self, t):
        name = {"ESP32S3": "LX7", "ESP32S2": "LX7", "ESP32": "LX6"}
        k = next((v for c, v in name.items() if self.chip.replace("-", "").startswith(c)), "")
        return f"Xtensa {k}".strip() + (f", {len(t.cores())} cores" if len(t.cores()) > 1 else "")

    def _memory(self, t, elf: Elf, pc: int, a0: int, sp: int, limit: int, known: list) -> list[str]:
        """Follow the chain that the window overflow handlers left in memory: each frame's caller is saved just below its stack pointer."""
        out = known
        while len(out) < limit and a0:
            ret = a0 & 0x3FFFFFFF | pc & 0xC0000000
            if not elf.function_at(ret - 3):
                break
            out.append((ret, False))
            if not self.is_ram(sp) or sp & 15:
                break
            try:
                a0, nsp = struct.unpack("<2I", t.read(sp - 16, 8))
            except Exception:
                break
            if nsp <= sp:
                break
            sp = nsp
        return unwind.show(elf, out)

    def here(self, t, elf):
        pc = t.reg("pc")
        ar = [t.reg(f"ar{i}") for i in range(64)]
        wb, ws = t.reg("windowbase") & 15, t.reg("windowstart")
        if elf is None:
            return [f"PC {pc:#010x}", f"A0 {ar[wb * 4]:#010x} (set `elf` in the board profile to see function names)"]
        frames = [(pc, True)]
        f = elf.function_at(pc)
        a0, sp = ar[wb * 4], ar[wb * 4 + 1]
        if f and f[0] == pc:  # stopped before `entry` has turned the window
            inc = t.reg("ps") >> 16 & 3
            a0 = ar[(wb + inc) % 16 * 4] & 0x3FFFFFFF | inc << 30
            if inc:
                ret = a0 & 0x3FFFFFFF | pc & 0xC0000000
                if elf.function_at(ret - 3):
                    frames.append((ret, False))
                a0 = ar[wb * 4]
        while len(frames) < 12 and a0 >> 30:
            back = (wb - (a0 >> 30)) % 16
            if not ws >> back & 1:
                break  # this caller's registers have been moved to its stack
            ret = a0 & 0x3FFFFFFF | pc & 0xC0000000
            if not elf.function_at(ret - 3):
                return unwind.show(elf, frames)
            frames.append((ret, False))
            wb = back
            a0, sp = ar[wb * 4], ar[wb * 4 + 1]
        return self._memory(t, elf, pc, a0, sp, 12, frames)

    def task_where(self, t, elf, sp, stack_end):
        left, pc, _, a0, a1 = struct.unpack("<5I", t.read(sp, 20))
        if left:  # interrupted: all its registers were saved
            if not elf.function_at(pc) and not 0x40000000 <= pc < 0x40070000:  # code or the chip's ROM
                return []
            frames = self._memory(t, elf, pc, a0, a1, 8, [(pc, True)])
        else:  # it called vPortYield: that function's own return address was saved, and its window is on the stack
            frames = self._memory(t, elf, 0x40000000, pc, sp, 8, [])
        return [x.split(" ", 1)[1] for x in frames]

    def mode(self, t, svd):
        ps = t.reg("ps")
        return f"Interrupt level {ps & 15}{', in an exception' if ps & 16 else ''}" + (": interrupts at or below this level are blocked" if ps & 15 else "")

    def _explain(self, cause, vaddr, elf, svd):
        n, d = XT_CAUSES.get(cause, (f"cause {cause}", "see the exception causes in the chip's manual"))
        out = [f"EXCCAUSE={cause} {n}: {d}."]
        if cause in (2, 3, 9, 16, 20, 24, 28, 29):
            out.append(f"  Address: EXCVADDR={vaddr:#010x}{describe(vaddr, elf, svd)}")
        return out

    def fault_report(self, t, elf, svd):
        out = []
        for core, a in _esp_frames(t, elf):
            w = struct.unpack("<22I", t.read(a, 88))  # XtExcFrame: exit, pc, ps, a0..a15, sar, exccause, excvaddr
            out.append(f"ESP-IDF's panic handler has run on core {core}.")
            if (why := _esp_abort(t, elf)):
                out.append(why)
            else:
                out += self._explain(w[20], w[21], elf, svd)
                if w[20] in (1, 4, 7):
                    out.append("  The panic handler also uses small numbers here for watchdogs and cache errors: the serial log names those.")
            out += ["Registers when it happened:", "  pc={:#010x} ps={:#010x} ".format(w[1], w[2]) + " ".join(f"a{i}={w[3 + i]:#010x}" for i in range(8))]
            out += ["Where it was:"] + ["  " + x for x in self._memory(t, elf, w[1], w[3], w[4], 12, [(w[1], True)])]
        if out:
            return "\n".join(out)

        def one(i: int, who: str) -> list[str]:
            ps, r = t.reg("ps"), []
            if ps & 16 and t.reg("exccause") not in (1, 4, 5):
                r += [f"{who} is in an exception."] + self._explain(t.reg("exccause"), t.reg("excvaddr"), elf, svd)
                epc = t.reg("epc1")
                r.append(f"  At: EPC1={epc:#010x}{f' {elf.where(epc)}' if elf else ''}")
            else:
                r.append(f"{who} shows no crash: it is not in an exception, and no panic was recorded.")
            return r + [f"Where {who} is now:"] + ["  " + x for x in self.here(t, elf)]
        return "\n".join(_by_core(t, one))

    def irq_report(self, t, elf, svd):
        if t.state() != "halted":
            with t.paused():
                return self.irq_report(t, elf, svd)

        def one(i: int, who: str) -> list[str]:
            en, pend, ps = t.reg("intenable"), t.reg("interrupt"), t.reg("ps")
            r = [f"{who}: {f'interrupts at level {ps & 15} and below are blocked now' if ps & 15 else 'no interrupt level is blocked now'}. Higher level = more urgent. C handlers can use levels 1 to 3."]
            for b in range(32):
                if en >> b & 1 or (pend >> b & 1 and b in XT_INTERNAL):
                    r.append(f"  int {b}{f' ({XT_INTERNAL[b]})' if b in XT_INTERNAL else ''}: level {XT_LEVELS[b]}, "
                             f"{'enabled' if en >> b & 1 else 'NOT enabled'}{', PENDING' if pend >> b & 1 else ''}")
            return r
        out = _by_core(t, one)
        if elf:
            out += _esp_interrupts(t, elf, svd, lambda cpu, n: XT_LEVELS[n])
        return "\n".join(out)


# ---- AVR ----------------------------------------------------------------------------------

class Avr(Arch):
    machine, label = "avr", "AVR"
    core_regs = ["pc", "sp", "sreg", *(f"r{i}" for i in range(32))]
    ram = ((0x800000, 0x810000),)
    irq_stack_cost = 35

    def here(self, t, elf):
        pc, sp = t.reg("pc"), t.reg("sp")
        if elf is None:
            return [f"PC {pc:#x} (set `elf` in the board profile to see function names)"]
        # Return addresses are word addresses, high byte first, at any alignment.
        for n in (256, 64, 16, 8, 4, 2):
            try:
                raw = t.read(0x800000 + sp + 1, n)
                break
            except Exception:
                raw = b""
        big = any(s["p_vaddr"] < 0x800000 and s["p_vaddr"] + s["p_filesz"] > 0x20000 for s in elf.elf.iter_segments("PT_LOAD"))
        k = 3 if big else 2
        return unwind.show(elf, unwind.scan(elf, pc, [int.from_bytes(raw[i:i + k], "big") * 2 for i in range(len(raw) - k + 1)]))

    def mode(self, t, svd):
        return f"Interrupts are {'on' if t.reg('sreg') & 0x80 else 'OFF'} (SREG.I)"

    def fault_report(self, t, elf, svd):
        chain = self.here(t, elf)
        out = ["AVR has no fault exceptions: a wild pointer reads or writes something, and the program carries on. Look for its usual signs instead."]
        if any("__bad_interrupt" in x for x in chain):
            out.append("The CPU is in __bad_interrupt: an interrupt is enabled that has no ISR(). By default this jumps to address 0, which looks like a reset.")
        if elf and "__bss_end" in elf.symbols:
            free = 0x800000 + t.reg("sp") - elf.symbols["__bss_end"][0]
            out.append(f"The stack pointer is {free} bytes above the end of the variables." + (" The stack has run into them." if free < 0 else
                       " That is very little, and a heap would be in between." if free < 64 else ""))
        out.append("If it restarts by itself, read MCUSR before anything clears it: it tells power-on, reset pin, brown-out and watchdog apart.")
        return "\n".join(out + ["Where it is now:"] + ["  " + x for x in chain])

    def irq_report(self, t, elf, svd):
        if not elf or "__vectors" not in elf.symbols:
            return "Set `elf` in the board profile. Without it there is nothing to show: AVR enable bits are spread over the peripherals."
        used = sorted((int(m[1]), n) for n in elf.symbols if (m := re.fullmatch(r"__vector_(\d+)", n))
                      and elf.symbols[n][2] == "func" and elf.symbols[n][0] != elf.symbols.get("__bad_interrupt", (None,))[0])
        return "\n".join(["Interrupts with a handler in the image (lower vector = more urgent, and they don't nest):"]
                         + [f"  vector {i} -> {elf.where(elf.symbols[n][0])}" for i, n in used]
                         + ["AVR has no central list of enabled interrupts: check each peripheral's enable bit (TIMSK, UCSRB, EIMSK...) in the datasheet. "
                            "One that is enabled with no handler restarts the program."])


KINDS = {c.machine: c for c in (Arm, RiscV, Xtensa, Avr)}


def by_chip(chip: str) -> str | None:
    c = chip.upper().replace("-", "")
    if re.match(r"ESP32(C|H|P)\d|ESP32S31|GD32V|CH32V|CH32X|CH56|CH58|FE310|BL[678]\d\d|K210", c):
        return "riscv"
    if c.startswith("ESP32"):
        return "xtensa"
    if re.match(r"AT(MEGA|TINY|XMEGA)|AVR\d", c):
        return "avr"
    return "arm" if c.startswith(("STM32", "NRF5", "NRF9", "LPC", "MIMXRT", "ATSAM", "RP20", "GD32", "R7FA")) else None


def pick(elf: Elf | None, t: Target | None = None, chip: str = "") -> Arch:
    """The firmware image knows best, then the debug server, then the part number."""
    m = elf.machine if elf else getattr(t, "machine", None) or by_chip(chip) or "arm"
    return KINDS[m](chip)
