"""What every Cortex-M has: fault registers, exception frames, the NVIC, chip identification."""
from __future__ import annotations

import struct

from . import evidence
from .backends import Target, TargetError
from .elf import Elf
from .svd import Svd

CPUID, ICSR, VTOR, AIRCR, SCR = 0xE000ED00, 0xE000ED04, 0xE000ED08, 0xE000ED0C, 0xE000ED10
SHCSR, CFSR, HFSR, MMFAR, BFAR = 0xE000ED24, 0xE000ED28, 0xE000ED2C, 0xE000ED34, 0xE000ED38
ICTR, DHCSR, DEMCR, PCSR = 0xE000E004, 0xE000EDF0, 0xE000EDFC, 0xE000101C

CORES = {0xC20: "Cortex-M0", 0xC60: "Cortex-M0+", 0xC21: "Cortex-M1", 0xC23: "Cortex-M3", 0xC24: "Cortex-M4", 0xC27: "Cortex-M7",
         0xD20: "Cortex-M23", 0xD21: "Cortex-M33", 0xD22: "Cortex-M55", 0xD23: "Cortex-M85", 0xD24: "Cortex-M52"}
BASELINE = {0xC20, 0xC60, 0xC21, 0xD20}  # no CFSR, no BASEPRI

# DBGMCU_IDCODE device IDs, cross-checked against the open-source stlink tool's chip files. An ID covers a family, not one part.
STM32_IDS = {
    0x410: "STM32F101/F102/F103 medium-density", 0x412: "STM32F10x low-density", 0x414: "STM32F10x high-density", 0x418: "STM32F105/F107",
    0x420: "STM32F100 low/medium-density", 0x428: "STM32F100 high-density", 0x430: "STM32F10x XL-density", 0x411: "STM32F2",
    0x413: "STM32F405/407/415/417", 0x419: "STM32F42x/F43x", 0x423: "STM32F401xB/C", 0x433: "STM32F401xD/E", 0x431: "STM32F411",
    0x421: "STM32F446", 0x434: "STM32F469/F479", 0x441: "STM32F412", 0x458: "STM32F410", 0x463: "STM32F413/F423",
    0x449: "STM32F74x/F75x", 0x451: "STM32F76x/F77x", 0x452: "STM32F72x/F73x",
    0x440: "STM32F05x/F030x8", 0x442: "STM32F09x/F030xC", 0x444: "STM32F03x", 0x445: "STM32F04x/F070x6", 0x448: "STM32F07x/F070xB",
    0x422: "STM32F302xB/C, F303xB/C, F358", 0x432: "STM32F37x", 0x438: "STM32F303x6/8, F328, F334", 0x439: "STM32F301, F302x6/8, F318", 0x446: "STM32F302xD/E, F303xD/E, F398",
    0x415: "STM32L47x/L48x", 0x435: "STM32L43x/L44x", 0x461: "STM32L496/L4A6", 0x462: "STM32L45x/L46x", 0x464: "STM32L41x/L42x",
    0x470: "STM32L4R/L4S", 0x471: "STM32L4P/L4Q", 0x472: "STM32L552/L562",
    0x450: "STM32H74x/H75x", 0x480: "STM32H7A/H7B", 0x483: "STM32H72x/H73x", 0x484: "STM32H56x/H573", 0x474: "STM32H503", 0x485: "STM32H7R/H7S",
    0x468: "STM32G431/G441", 0x469: "STM32G47x/G48x", 0x479: "STM32G491/G4A1", 0x460: "STM32G07x/G08x", 0x466: "STM32G03x/G04x",
    0x467: "STM32G0Bx/G0Cx", 0x456: "STM32G05x/G06x", 0x482: "STM32U575/U585", 0x481: "STM32U59x/U5A", 0x476: "STM32U5F/U5G", 0x455: "STM32U535/U545",
    0x495: "STM32WB55/WB35", 0x494: "STM32WB15/WB10", 0x497: "STM32WL", 0x492: "STM32WBA5", 0x443: "STM32C011", 0x453: "STM32C031",
    0x417: "STM32L05x/L06x", 0x425: "STM32L03x/L04x", 0x447: "STM32L07x/L08x", 0x457: "STM32L01x/L02x", 0x416: "STM32L1 cat 1",
    0x429: "STM32L1 cat 2", 0x427: "STM32L1 cat 3", 0x436: "STM32L1 cat 4", 0x437: "STM32L1 cat 5",
    0x454: "STM32U375/U385", 0x459: "STM32U031", 0x489: "STM32U073/U083", 0x478: "STM32H52x/H53x", 0x44C: "STM32C051", 0x44D: "STM32C09x",
    0x493: "STM32C071",
}
IDCODE_ADDRS = (0xE0042000, 0x40015800, 0xE0044000, 0x5C001000)

CFSR_BITS = {
    0: ("IACCVIOL", "the CPU tried to execute from a region that forbids it: usually a bad function pointer or a corrupted return address"),
    1: ("DACCVIOL", "a load or store hit a region the MPU forbids"),
    3: ("MUNSTKERR", "an MPU fault while leaving an exception: the stack was bad on return"),
    4: ("MSTKERR", "an MPU fault while entering an exception: typically a stack overflow"),
    5: ("MLSPERR", "an MPU fault while saving floating-point state"),
    7: ("MMARVALID", "MMFAR holds the address"),
    8: ("IBUSERR", "an instruction fetch failed on the bus: the PC went to an address with nothing there"),
    9: ("PRECISERR", "a load or store failed on the bus, and the stacked PC is the instruction that did it"),
    10: ("IMPRECISERR", "a buffered store failed some time ago: the stacked PC is AFTER the culprit, not at it"),
    11: ("UNSTKERR", "a bus fault while leaving an exception: the stack was bad on return"),
    12: ("STKERR", "a bus fault while entering an exception: typically a stack overflow past the end of RAM"),
    13: ("LSPERR", "a bus fault while saving floating-point state"),
    15: ("BFARVALID", "BFAR holds the address"),
    16: ("UNDEFINSTR", "an undefined instruction: the PC is in data, or flash holds something other than the firmware"),
    17: ("INVSTATE", "a jump to an address with bit 0 clear, i.e. not Thumb: a NULL or corrupted function pointer"),
    18: ("INVPC", "a bad EXC_RETURN value: a corrupted stack or LR in an exception"),
    19: ("NOCP", "a floating-point instruction with the FPU switched off: CPACR was not set before it ran"),
    20: ("STKOF", "the stack limit register caught a stack overflow (Armv8-M)"),
    24: ("UNALIGNED", "an unaligned access that this instruction or setting forbids"),
    25: ("DIVBYZERO", "a division by zero with trapping switched on"),
}
EXCEPTIONS = {0: "thread mode", 2: "NMI", 3: "HardFault", 4: "MemManage", 5: "BusFault", 6: "UsageFault", 7: "SecureFault", 11: "SVCall",
              12: "DebugMonitor", 14: "PendSV", 15: "SysTick"}


def identify(t: Target) -> dict:
    cpuid = t.u32(CPUID)
    part = (cpuid >> 4) & 0xFFF
    out = {"cpuid": cpuid, "part": part, "core": CORES.get(part, f"unknown core {part:#x}"), "rev": f"r{(cpuid >> 20) & 15}p{cpuid & 15}"}
    if (cpuid >> 24) != 0x41:
        out["core"] = "not an Arm Cortex-M (is the board powered and out of reset?)"
        return out
    for a in IDCODE_ADDRS:
        try:
            v = t.u32(a)
        except Exception:
            continue
        if (v & 0xFFF) in STM32_IDS:
            out.update(stm32=STM32_IDS[v & 0xFFF], dev_id=v & 0xFFF, rev_id=v >> 16, idcode_addr=a)
            break
    return out


def exception_name(n: int, svd: Svd | None) -> str:
    if n in EXCEPTIONS:
        return EXCEPTIONS[n]
    if n >= 16:
        name = svd.interrupts.get(n - 16) if svd else None
        return f"IRQ{n - 16}{f' ({name})' if name else ''}"
    return f"exception {n}"


def _is_ram(a: int) -> bool:
    return 0x10000000 <= a < 0x10100000 or 0x20000000 <= a < 0x40000000 or 0x60000000 <= a < 0xA0000000


def _call_before(word: int, elf: Elf) -> tuple[bool, str | None]:
    """Is this a return address, and if the call before it is direct, which function did it call?"""
    if not word & 1 or word >= 0x20000000 or word < 0x40:
        return False, None
    a = word & ~1
    if not elf.function_at(a - 2):
        return False, None
    prev = elf.code(a - 4, 4)
    if prev is None:
        return False, None
    h1, h2 = struct.unpack("<HH", prev)
    if h1 >> 11 == 0b11110 and h2 & 0xD000 == 0xD000:
        f = elf.function_at(elf.branch_target(a - 4, h1, h2))
        return (True, f[2]) if f else (False, None)
    return (h2 & 0xFF87) == 0x4780, None  # BLX register


def backtrace(t: Target, elf: Elf | None, pc: int, lr: int, sp: int, limit: int = 12, stack_end: int | None = None) -> list[str]:
    """PC, then the callers found in LR and on the stack.

    There is no unwind information to rely on, so each candidate return address is checked against the call instruction before
    it: a direct call has to lead to the function above. That weeds out nearly all stale addresses.
    """
    if elf is None:
        return [f"PC {pc:#010x}", f"LR {lr:#010x} (set `elf` in the board profile to see function names)"]
    out = [f"{pc:#010x} {elf.where(pc)}"]
    words = [lr]
    if _is_ram(sp):
        size = 1024 if stack_end is None else max(0, min(1024, (stack_end - sp) & ~3))
        for n in (size, 128, 32):
            try:
                words += [w for (w,) in struct.iter_unpack("<I", t.read(sp & ~3, min(n, size)))] if size else []
                break
            except Exception:
                continue
    else:
        out.append(f"(SP {sp:#010x} is outside RAM, so there is no stack to read)")
    f = elf.function_at(pc)
    inner = f[2] if f else None
    for w in words:
        if len(out) >= limit:
            break
        ok, callee = _call_before(w, elf)
        if not ok:
            continue
        # A tail call replaces the callee's frame, so also accept a callee that leads to the function above.
        if callee and inner and callee != inner and inner not in elf.calls_from(callee):
            continue
        out.append(f"{w:#010x} {elf.where((w & ~1) - 2)}")
        inner = elf.function_at((w & ~1) - 2)[2]
    return out


def fault_report(t: Target, elf: Elf | None, svd: Svd | None) -> str:
    """Decode why the CPU faulted. The CPU must be halted."""
    part = (t.u32(CPUID) >> 4) & 0xFFF
    xpsr = t.reg("xpsr")
    exc = xpsr & 0x1FF
    out = [f"CPU is in {exception_name(exc, svd)}."]
    if part in BASELINE:
        out.append(f"{CORES[part]} has no fault status registers, so only the stacked registers can tell what happened.")
        cfsr = hfsr = 0
    else:
        cfsr, hfsr = t.u32(CFSR), t.u32(HFSR)
        out.append(f"CFSR={cfsr:#010x} HFSR={hfsr:#010x}")
        if hfsr & 2:
            out.append("  VECTTBL: reading the vector table failed. Check VTOR and that the table is where it points.")
        if hfsr & (1 << 30):
            out.append("  FORCED: a configurable fault escalated to HardFault. The CFSR bits below are the real cause.")
        if hfsr & (1 << 31):
            out.append("  DEBUGEVT: a breakpoint instruction ran with no debugger attached.")
        out += [f"  {n}: {d}" for b, (n, d) in CFSR_BITS.items() if cfsr >> b & 1]
        if cfsr & 0x80:
            a = t.u32(MMFAR)
            out.append(f"  Address: MMFAR={a:#010x}{_describe_address(a, elf, svd)}")
        if cfsr & 0x8000:
            a = t.u32(BFAR)
            out.append(f"  Address: BFAR={a:#010x}{_describe_address(a, elf, svd)}")
        if exc not in (3, 4, 5, 6, 7) and (cfsr or hfsr):
            out.append("  Note: the CPU is not in a fault handler now. These bits stay set until software clears them, so they may be old.")
        if not cfsr and not hfsr:
            out.append("  No fault bits are set. If the CPU sits in a default handler, an interrupt is enabled without a handler: see irq_report.")
    lr = t.reg("lr")
    if exc and lr >= 0xFFFFFF00 or (lr & 0xFFFFFF80) == 0xFFFFFF80:
        frames = [("LR", lr)]
    else:
        frames = []
        if exc:
            out.append("LR no longer holds EXC_RETURN because the handler has called or been compiled with a prologue; trying both stacks.")
    sps = []
    if frames:
        sps = [("PSP", t.reg("psp"))] if lr & 4 else [("MSP", _msp(t))]
        out.append(f"EXC_RETURN={lr:#010x}: the fault came from {'thread' if lr & 8 else 'handler'} mode, on the {sps[0][0]} stack"
                   f"{', with floating-point state saved' if not lr & 0x10 and part not in BASELINE else ''}.")
    elif exc:
        try:
            sps = [("PSP", t.reg("psp")), ("MSP", _msp(t))]
        except TargetError:
            sps = [("SP", t.reg("sp"))]
    shown = False
    for name, sp in sps:
        f = _frame(t, sp, elf, scan=not frames)
        if f is None:
            continue
        shown = True
        addr, r = f
        out.append(f"Stacked registers at {addr:#010x} ({name}):")
        out.append("  " + " ".join(f"{k}={v:#010x}" for k, v in zip(("r0", "r1", "r2", "r3", "r12", "lr", "pc", "xpsr"), r)))
        if cfsr & (1 << 10):
            out.append("  The faulting store ran shortly BEFORE this PC. To pin it down, set DISDEFWBUF in ACTLR (Cortex-M3/M4) and reproduce.")
        size = 104 if frames and not lr & 0x10 and part not in BASELINE else 32
        after = addr + size + (4 if r[7] & 0x200 else 0)
        out += ["Where it was:"] + ["  " + x for x in backtrace(t, elf, r[6], r[5], after)]
    if exc and not shown:
        out.append("No exception frame could be read: the stack pointer itself is probably bad (stack overflow or corruption).")
    if not exc:
        out += ["Where it is now:"] + ["  " + x for x in backtrace(t, elf, t.reg("pc"), lr, t.reg("sp"))]
    return "\n".join(out)


def _msp(t: Target) -> int:
    try:
        return t.reg("msp")
    except TargetError:
        return t.reg("sp")


def _frame(t: Target, sp: int, elf: Elf | None, scan: bool):
    """The 8 stacked words. With scan, look a little way up the stack for something that is a frame."""
    if not _is_ram(sp):
        return None
    try:
        raw = t.read(sp & ~3, 32 * 8 if scan else 32)
    except Exception:
        try:
            raw = t.read(sp & ~3, 32)
        except Exception:
            return None
    words = struct.unpack(f"<{len(raw) // 4}I", raw)
    for i in range(0, len(words) - 7) if scan else (0,):
        r = words[i:i + 8]
        if not scan:
            return sp, r
        if r[7] & 0x01000000 and r[7] & 0x00FF0000 == 0 and not r[6] & 1 and elf and elf.function_at(r[6]):
            return sp + i * 4, r
    return None


def _describe_address(a: int, elf: Elf | None, svd: Svd | None) -> str:
    if a < 0x400:
        return " (close to zero: almost certainly a NULL pointer plus a member offset)"
    if svd and 0x40000000 <= a < 0x60000000:
        for p in svd.peripherals.values():
            if 0 <= a - p.base < 0x400:
                r = svd.at(a)
                return f" ({p.name}{f'.{r.name}' if r else f'+{a - p.base:#x}'}: check that its clock is enabled in RCC)"
        return " (peripheral space with no peripheral there)"
    if elf:
        w = elf.where(a)
        if not w.startswith("0x"):
            return f" ({w})"
    return ""


def irq_report(t: Target, elf: Elf | None, svd: Svd | None) -> str:
    part = (t.u32(CPUID) >> 4) & 0xFFF
    base = part in BASELINE
    lines = 32 if base else min(496, ((t.u32(ICTR) & 0xF) + 1) * 32)
    n = lines // 32
    words = lambda a, k=n: struct.unpack(f"<{k}I", t.read(a, 4 * k))
    en, pend = words(0xE000E100), words(0xE000E200)
    act = (0,) * n if base else words(0xE000E300)
    ipr = t.read(0xE000E400, lines)
    shpr = t.read(0xE000ED18, 12)
    vtor = t.u32(VTOR) if part != 0xC20 else 0
    icsr = t.u32(ICSR)
    bits = 2 if base else (svd.prio_bits if svd and svd.prio_bits else None)
    prigroup = 0 if base else (t.u32(AIRCR) >> 8) & 7
    out = [f"Vector table at {vtor:#010x}. "
           f"Running now: {exception_name(icsr & 0x1FF, svd)}. Priority bits: {bits or 'unknown (no SVD)'}. PRIGROUP={prigroup}."]
    if bits and not base and prigroup > 7 - bits:
        out.append(f"  PRIGROUP={prigroup} leaves subpriority bits: interrupts that differ only in those bits do NOT preempt each other. "
                   "FreeRTOS on Cortex-M expects none.")
    maxsys = _freertos_ceiling(t, elf)
    if maxsys:
        out.append(f"  FreeRTOS ceiling: only interrupts with priority register value >= {maxsys:#04x}"
                   f"{f' (level {maxsys >> (8 - bits)} or a larger number)' if bits else ''} may call ...FromISR functions.")

    def level(b: int) -> str:
        return f"{b >> (8 - bits)}" if bits else f"{b:#04x}"

    out.append("System handlers: " + ", ".join(f"{EXCEPTIONS[x]} prio {level(shpr[x - 4])}" for x in ((11, 14, 15) if base else (4, 5, 6, 11, 14, 15))))
    out.append("Enabled interrupts (lower number = more urgent):")
    rows, warn, ladder = [], [], []
    vec = t.read(vtor, 4 * (16 + lines)) if any(en) or any(pend) else b""
    for i in range(lines):
        w, b = i // 32, 1 << (i % 32)
        is_en, is_pend, is_act = bool(en[w] & b), bool(pend[w] & b), bool(act[w] & b)
        if not (is_en or is_pend or is_act):
            continue
        h = struct.unpack_from("<I", vec, 4 * (16 + i))[0]
        fn = elf.function_at(h) if elf else None
        hname = fn[2] if fn else f"{h:#010x}"
        name = (svd.interrupts.get(i) if svd else None) or f"IRQ{i}"
        state = "+".join(s for s, on in (("enabled", is_en), ("PENDING", is_pend), ("ACTIVE", is_act)) if on)
        before = len(warn)
        rows.append((ipr[i], f"  {name} (IRQ{i}) prio {level(ipr[i])} {state} -> {hname}"))
        if is_en and fn and _is_default(elf, fn, name):
            warn.append(f"{name} is enabled but its vector is the default handler ({hname}): the CPU will hang there when it fires.")
        if is_en and elf and fn and maxsys and ipr[i] < maxsys:
            api = sorted(c for c in elf.calls_from(fn[2]) if c.endswith("FromISR"))
            if api:
                warn.append(f"{name} has priority {level(ipr[i])}, above the FreeRTOS ceiling of {level(maxsys)}, and its handler calls {', '.join(api)}. "
                            "That can corrupt the kernel's lists. Raise the priority number.")
        if is_pend and not is_en:
            warn.append(f"{name} is pending but not enabled, so it will never run.")
        ladder.append({"name": name, "raw": ipr[i], "level": level(ipr[i]), "state": state, "handler": hname, "problems": warn[before:]})
    evidence.attach("interrupts", {
        "rows": ladder, "ceiling": maxsys, "ceiling_level": level(maxsys) if maxsys else None,
        "system": [{"name": EXCEPTIONS[x], "raw": shpr[x - 4], "level": level(shpr[x - 4])} for x in (11, 14, 15)]})
    out += [r for _, r in sorted(rows)] or ["  none"]
    if warn:
        out += ["Problems found:"] + [f"  - {w}" for w in warn]
    return "\n".join(out)


def _is_default(elf: Elf, fn, irq_name: str) -> bool:
    if "default" in fn[2].lower() or fn[2] in ("Infinite_Loop", "z_irq_spurious"):
        return True
    # Weak aliases: many ..._IRQHandler symbols on one address.
    return sum(1 for a, _, n in elf._funcs if a == fn[0] and n.endswith("Handler")) > 5


def _freertos_ceiling(t: Target, elf: Elf | None) -> int | None:
    """configMAX_SYSCALL_INTERRUPT_PRIORITY as the kernel recorded it (only kept when configASSERT is on)."""
    if elf and "ucMaxSysCallPriority" in elf.symbols:
        return t.read(elf.symbols["ucMaxSysCallPriority"][0], 1)[0] or None
    return None
