"""MCP server for the board: everything that goes through the debug probe or the serial port."""
from __future__ import annotations

import atexit
import functools
import inspect
import json
import re
import struct
import threading

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from . import arch as archmod
from . import backends, bench, cortexm, crashlog, debugmap, docs, elf as elfmod, evidence, guard, profile, rtos, signals, svd as svdmod, views

server = MCPServer("probewise-probe", instructions=(
    "Look at and control a microcontroller board (Arm Cortex-M, RISC-V, ESP32, AVR) through its debug probe. Read before you theorise: take evidence from the target "
    "(fault_report, rtos_report, irq_report, reg_read) before proposing a cause, and check a fix on the target afterwards. Answers end with a number such as [P3]. When the cause is clear, or the user "
    "asks where the problem is, draw it with debug_map, which cites those numbers."))
_lock = threading.RLock()
_target: backends.Target | None = None

READ = ToolAnnotations(read_only_hint=True, open_world_hint=False)
RUN = ToolAnnotations(read_only_hint=False, destructive_hint=False, open_world_hint=False)
WRITE = ToolAnnotations(read_only_hint=False, destructive_hint=True, open_world_hint=False)


def tool(annotations=READ, record=True):
    """Serialise calls, turn expected errors into text, and number each answer the agent gets so that debug_map can cite it."""
    def deco(fn):
        @functools.wraps(fn)
        def run(*a, **k):
            with _lock:
                try:
                    return fn(*a, **k)
                except (backends.TargetError, KeyError, ValueError, FileNotFoundError, RuntimeError) as e:
                    return f"Error: {e.args[0] if e.args else e}"
                except (TimeoutError, ConnectionError, OSError) as e:
                    _drop()
                    return f"Error: lost the connection to the target ({e}). Call probe_connect again."

        @functools.wraps(fn)
        def recorded(*a, **k):
            with _lock:
                evidence.begin()
                out = run(*a, **k)
                return f"{out}\n[{_record(fn, a, k, out)}]" if not out.startswith("Error:") else out
        run.recorded = recorded if record else run
        server.tool(annotations=annotations, structured_output=False)(run.recorded)
        return run
    return deco


def _record(fn, a, k, out: str) -> str:
    more = {}
    try:
        e = _elf()
        if fn.__name__ in ("fault_report", "crash_log_decode"):
            more["frames"] = debugmap.frames(out, e)
        if "tasks" in evidence._attached:
            debugmap.task_code(evidence._attached["tasks"], e)
    except (OSError, ValueError):
        pass  # the sources are a bonus: never lose a reading over them
    return evidence.add("P", fn.__name__, dict(inspect.signature(fn).bind(*a, **k).arguments), out, more)


def _drop():
    global _target
    t, _target = _target, None
    if t:
        try:
            t.close()
        except Exception:
            pass


atexit.register(_drop)


def tgt() -> backends.Target:
    if _target is None:
        raise backends.TargetError("Not connected. Call probe_connect first.")
    return _target


def _elf(required=False):
    p = profile.resolve(profile.load().get("elf"))
    if p is None:
        if required:
            raise ValueError("No firmware ELF is set. Set `elf` in the board profile to the unstripped build output.")
        return None
    return elfmod.load(p) if required or p.exists() else None


def _arch(e=None) -> archmod.Arch:
    return archmod.pick(e or _elf(), _target, profile.load().get("chip") or "")


def _svd(required=False):
    p = profile.resolve(profile.load().get("svd"))
    if p is None:
        if required:
            raise ValueError("No SVD file is set, so register names are unknown. Set `svd` in the board profile, or use mem_read with an address "
                             "from the reference manual.")
        return None
    return svdmod.load(p) if required or p.exists() else None


def _may_halt():
    if profile.load().get("halt_ok") is False:
        raise backends.TargetError("The board profile says halt_ok = false: stopping the CPU is not safe on this board. "
                                   "Use the tools that read while it runs, or ask the user.")


def _halts_for_reads():
    """Reads through a GDB server stop the CPU for a moment, so halt_ok = false rules them out too."""
    if not tgt().live_reads:
        _may_halt()


def _addr(text: str) -> int:
    s = text.strip()
    try:
        return int(s, 0)
    except ValueError:
        pass
    e = _elf(True)
    name, _, off = s.partition("+")
    if name.strip() in e.symbols:
        return e.symbols[name.strip()][0] + (int(off, 0) if off else 0)
    raise ValueError(f"'{text}' is neither an address nor a symbol in {e.path.name}")


def _image_mismatch(t, e) -> str:
    """Compare the start of the code with the ELF: debugging with the wrong image misleads everything after it."""
    if e.machine != "arm":
        for seg in e.elf.iter_segments("PT_LOAD"):
            n = min(seg["p_filesz"], 512) & ~3
            if n and seg["p_flags"] & 1:
                try:
                    same = t.read(seg["p_vaddr"], n) == seg.data()[:n]
                except Exception:
                    return f"Could not read the code at {seg['p_vaddr']:#010x} to compare it with {e.path.name}."
                return (f"The code on the board matches {e.path.name} (first {n} bytes compared)." if same else
                        f"WARNING: the code at {seg['p_vaddr']:#010x} does not match {e.path.name}. The board runs a different build, or is still in its "
                        "bootloader, so symbols and line numbers will be wrong.")
        return ""
    for seg in e.elf.iter_segments("PT_LOAD"):
        n = min(seg["p_filesz"], 512) & ~3
        if n and seg["p_flags"] & 1 and seg["p_paddr"] < 0x20000000:
            if t.read(seg["p_paddr"], n) != seg.data()[:n]:
                return (f"WARNING: flash at {seg['p_paddr']:#010x} does not match {e.path.name}. The board runs a different build, so symbols and "
                        "line numbers will be wrong. Flash this build or point `elf` at the right one.")
            return f"Flash matches {e.path.name} (first {n} bytes compared)."
    return ""


# ---- connection ---------------------------------------------------------------------------

@tool(record=False)
def probe_list() -> str:
    """List the debug probes plugged into this computer (ST-Link, J-Link, CMSIS-DAP). Does not touch the board."""
    ps = backends.list_probes()
    if not ps:
        return ("No probe found. Check the USB cable (some only carry power), the ST-Link or J-Link driver on Windows, and the udev rules on Linux.")
    return "\n".join(f"{p['name']} uid={p['uid']}{f' on {p['board']}' if p['board'] else ''}{f' (chip {p['chip']})' if p['chip'] else ''}" for p in ps)


@tool(RUN)
def probe_connect(under_reset: bool = False) -> str:
    """Connect to the board described in the board profile and identify the chip. Leaves the program running.

    With backend=pyocd the CPU is not stopped. With backend=gdb the server stops it for a moment on attach. under_reset resets
    the board: use it only when a normal connection fails because the firmware sleeps or reuses the debug pins.
    """
    global _target
    _drop()
    p = profile.load()
    if (p.get("backend") or "pyocd") == "gdb":
        if p.get("halt_ok") is False:
            return "Error: halt_ok = false, and a GDB server stops the CPU to attach and to read. Use backend = pyocd on this board."
        e = _elf()
        _target = backends.GdbTarget(p.get("gdb_address") or "127.0.0.1:3333", p.get("gdb_server") or "openocd",
                                     e.machine if e else archmod.by_chip(p.get("chip") or ""), p.get("chip") or "")
    else:
        e = _elf()
        kind = e.machine if e else archmod.by_chip(p.get("chip") or "")
        if kind not in (None, "arm"):
            return (f"Error: pyOCD only drives Arm chips, and this is {archmod.KINDS[kind].label}. Start a GDB server for the board (for ESP32 chips: "
                    "openocd -f board/<chip>-builtin.cfg) and set backend = gdb. The board-setup skill has the commands.")
        _target = backends.PyocdTarget(p.get("chip"), p.get("probe_uid"), under_reset=under_reset)
    t = _target
    a = _arch()
    if a.machine == "arm":
        i = cortexm.identify(t)
        core = f"{i['core']} {i['rev']}"
    else:
        with t.paused():
            i, core = {}, a.identify(t)
    out = [f"Connected through {t.name}.", f"Core: {core}. CPU is {t.state()}."]
    if getattr(t, "note", ""):
        out.append(t.note)
    if "stm32" in i:
        out.append(f"Chip ID {i['dev_id']:#05x}: {i['stm32']} (revision ID {i['rev_id']:#06x}: look it up in the errata sheet).")
    chip = p.get("chip")
    if not chip:
        out.append("The board profile has no `chip`. Ask the user for the exact part number: registers and rules differ from chip to chip." if not i else
                   "The board profile has no `chip`. The ID gives the family; ask the user for the exact part number printed on the chip, and set it.")
    e = _elf()
    if e:
        out.append(_image_mismatch(t, e))
        if (kind := rtos.detect(e)):
            out.append(f"RTOS in the image: {kind}.")
    else:
        out.append("No ELF is set (or it isn't built), so there are no symbols. Set `elf` in the board profile.")
    if not _svd():
        out.append("No SVD is set, so registers have no names. Set `svd` in the board profile.")
    if p.get("safety_notes"):
        out.append(f"SAFETY NOTES from the user: {p['safety_notes']}")
    return "\n".join(x for x in out if x)


@tool(RUN, record=False)
def probe_disconnect() -> str:
    """Disconnect and leave the program running. Frees the probe for other tools such as STM32CubeIDE."""
    _drop()
    return "Disconnected."


@tool()
def target_status() -> str:
    """Whether the CPU is running, halted or asleep, and where it is if halted. Never stops it."""
    t = tgt()
    s = t.state()
    if s != "halted":
        return f"CPU is {s}."
    e = _elf()
    pc = t.reg("pc")
    return f"CPU is halted at {e.where(pc) if e else hex(pc)}."


@tool(RUN)
def target_control(action: str) -> str:
    """Change what the CPU is doing. action: halt, resume, step (one instruction), reset (and run), or reset_halt (stop at the first instruction).

    Halting freezes everything the firmware controls: motors, power stages, radio links and watchdogs. Resume when you are done.
    """
    t = tgt()
    if action in ("halt", "step", "reset", "reset_halt"):
        _may_halt()
    if action.startswith("reset") and guard.read_only():
        return "Error: refused, the plugin is in read-only mode."
    fn = {"halt": t.halt, "resume": t.resume, "step": t.step, "reset": lambda: t.reset(False), "reset_halt": lambda: t.reset(True)}.get(action)
    if not fn:
        return "Error: action must be halt, resume, step, reset or reset_halt"
    fn()
    return target_status_text()


def target_status_text() -> str:
    t = tgt()
    s = t.state()
    if s != "halted":
        return f"CPU is {s}."
    e, pc = _elf(), t.reg("pc")
    return f"CPU is halted at {pc:#010x}{f' {e.where(pc)}' if e else ''}."


@tool(RUN)
def breakpoint(location: str, enable: bool = True, watch_bytes: int = 0) -> str:
    """Set or clear a hardware breakpoint at a function or address. Most chips have 2 to 8.

    With watch_bytes=1, 2 or 4, stop when that variable is written instead: the way to catch memory corruption. Then poll
    target_status until it says halted.
    """
    if enable:
        _may_halt()
    a = _addr(location)
    if watch_bytes:
        if watch_bytes not in (1, 2, 4) or a % watch_bytes:
            return "Error: watch_bytes must be 1, 2 or 4, and the address aligned to it"
        tgt().watchpoint(a, watch_bytes, enable)
    else:
        tgt().breakpoint(a, enable)
    return f"{'Watchpoint' if watch_bytes else 'Breakpoint'} {'set' if enable else 'cleared'} at {a:#010x} ({location})."


# ---- registers, memory, variables ---------------------------------------------------------

@tool()
def core_registers() -> str:
    """Read the CPU's registers and show where it is, for each core. The CPU must be halted."""
    t, e = tgt(), _elf()
    a = _arch(e)
    if a.machine != "arm":
        if t.state() != "halted":
            return "Error: the CPU is running. Halt it to read its registers."
        return "\n".join(archmod._by_core(t, lambda i, who: _registers(t, e, a, who)))
    vals = {r: t.reg(r) for r in backends.CORE_REGS}
    out = ["  ".join(f"{r}={vals[r]:#010x}" for r in backends.CORE_REGS[i:i + 4]) for i in range(0, 17, 4)]
    sp = []
    for r in backends.SPECIAL_REGS:
        try:
            sp.append(f"{r}={t.reg(r):#x}")
        except Exception:
            pass
    out.append("  ".join(sp))
    if e:
        out.append(f"PC is {e.where(vals['pc'])}; LR is {e.where(vals['lr']) if vals['lr'] < 0xE0000000 else 'EXC_RETURN'}")
    out.append(f"Mode: {cortexm.exception_name(vals['xpsr'] & 0x1FF, _svd())}")
    return "\n".join(out)


def _registers(t, e, a, who: str) -> list[str]:
    vals = {}
    for r in a.core_regs + a.special_regs:
        try:
            if a.machine == "xtensa" and r[0] == "a" and r[1:].isdigit():  # the window: a0..a15 are 16 of the 64 real registers
                vals[r] = t.reg(f"ar{((t.reg('windowbase') & 15) * 4 + int(r[1:])) % 64}")
            else:
                vals[r] = t.reg(r)
        except Exception:
            pass
    cells = [f"{k}={v:#x}" for k, v in vals.items()]
    out = [f"{who}:"] + ["  " + "  ".join(cells[i:i + 6]) for i in range(0, len(cells), 6)]
    if e:
        out.append(f"  PC is {e.where(vals['pc'])}")
    return out + [f"  {m}" for m in [a.mode(t, _svd())] if m]


@tool()
def mem_read(address: str, length: int = 64, width: int = 4) -> str:
    """Read target memory by address or symbol ('0x20000000', 'rx_buffer+0x10'). For C variables, var_read is clearer.

    Does not work around read side effects: use reg_read for peripherals, which warns about them.
    """
    if not 1 <= length <= 4096 or width not in (1, 2, 4):
        return "Error: length must be 1 to 4096 bytes and width 1, 2 or 4"
    _halts_for_reads()
    a = _addr(address)
    s = _svd()
    r = s.at(a) if s else None
    in_periph = s and (0x40000000 <= a < 0x60000000 if _arch().machine == "arm" else
                       any(p.base < a + length and a < p.base + max((x.offset + x.size // 8 for x in p.registers.values()), default=0)
                           for p in s.peripherals.values()))
    if r and r.read_side_effect:
        return f"Error: {r.full_name} was not read, because {r.read_side_effect}. Use reg_read with force=true if you accept that."
    if in_periph and length > 4:
        return "Error: read peripherals one register at a time with reg_read. A block read can pop FIFOs and clear flags."
    data = tgt().read(a, length)
    fmt = {1: "B", 2: "H", 4: "I"}[width]
    out = []
    for i in range(0, len(data), 16):
        row = data[i:i + 16]
        k = len(row) // width
        cells = " ".join(f"{v:0{width * 2}x}" for v in struct.unpack(f"<{k}{fmt}", row[:k * width])) + " " + row[k * width:].hex()
        out.append(f"{a + i:08x}: {cells.strip():<{16 // width * (width * 2 + 1)}} {''.join(chr(c) if 32 <= c < 127 else '.' for c in row)}")
    return "\n".join(out)


@tool(WRITE)
def mem_write(address: str, value: str, width: int = 4) -> str:
    """Write one value to RAM or a peripheral, then read it back. Flash, option bytes and the flash controller are refused."""
    a, v = _addr(address), int(value, 0)
    if width not in (1, 2, 4) or a % width or not 0 <= v < 1 << (8 * width):
        return "Error: width must be 1, 2 or 4, the address aligned to it, and the value has to fit"
    if (why := guard.check_write(a, width, _svd(), _arch())):
        return f"Error: refused, {why}."
    _halts_for_reads()
    t = tgt()
    t.write(a, v.to_bytes(width, "little"))
    s = _svd()
    r = s.at(a) if s else None
    if r and r.read_side_effect:
        return f"Wrote {v:#x} to {a:#010x}. Not read back, because {r.read_side_effect}."
    back = int.from_bytes(t.read(a, width), "little")
    return f"Wrote {v:#x} to {a:#010x}; it now reads {back:#x}." + (
        "" if back == v else " That differs: the bits may be read-only or write-1-to-clear, the peripheral's clock may be off, or the firmware changed it.")


def _doc_ref(per: str, reg: str) -> str:
    """Where the indexed manual defines this register."""
    f = profile.bench_dir() / "docs.sqlite"
    if not f.exists():
        return ""
    try:
        db = docs.connect(f)
        try:
            rows = docs.find_register(db, f"{per}_{reg}", profile.load().get("chip"), 1)
        finally:
            db.close()
    except Exception:
        return ""
    if not rows:
        return ""
    r = rows[0]
    warn = " (that chapter is for OTHER parts)" if r["applies_to_chip"] is False else ""
    return f"Manual: {r['doc']} p.{r['page']}, {r['title']}{warn}"


@tool()
def reg_read(name: str, force: bool = False) -> str:
    """Read a peripheral register from the board and decode every bit field, with the manual page that defines it.

    name is PERIPH.REG, such as RCC.CFGR, USART2.CR1 or TIM3.SMCR.SMS. Give only the peripheral (GPIOA) to read all its
    registers. Registers that change when read (data and status registers of UART, SPI, I2C) are skipped unless force=true.
    """
    s = _svd(True)
    per, reg, fld = s.find(name)
    _halts_for_reads()
    t = tgt()
    if reg is None:
        out = [f"{per.name} at {per.base:#010x}: {per.desc}"]
        for r in sorted(per.registers.values(), key=lambda r: r.offset)[:80]:
            if "write-only" in r.access:
                continue
            if r.read_side_effect and not force:
                out.append(f"  {r.name}: skipped, {r.read_side_effect}")
                continue
            try:
                v = int.from_bytes(t.read(r.address, r.size // 8), "little")
            except backends.TargetError as e:
                out.append(f"  {r.name}: {e}")
                continue
            on = ", ".join(f"{f.name}={f.get(v):#x}" if f.width > 3 else f"{f.name}={f.get(v)}" for f in r.fields if f.get(v))
            out.append(f"  {r.name} = {v:#0{r.size // 4 + 2}x}{'' if v != r.reset else ' (reset value)'}: {on or 'all fields 0'}")
        if all(" = 0x" not in x or int(x.split(" = ")[1].split()[0].rstrip(":"), 16) == 0 for x in out[1:]):
            out.append("Everything reads 0. The peripheral's clock is probably off: check its enable bit in RCC.")
        return "\n".join(out)
    if reg.read_side_effect and not force:
        return f"Not read: {reg.full_name}, because {reg.read_side_effect}. Pass force=true if you accept that."
    v = int.from_bytes(t.read(reg.address, reg.size // 8), "little")
    out = [f"{reg.full_name} at {reg.address:#010x} = {v:#0{reg.size // 4 + 2}x}" + (
        f" (reset value {reg.reset:#x})" if reg.reset is not None and v != reg.reset else " (its reset value)" if v == reg.reset else "")]
    lines = svdmod.decode(reg, v)
    out += [x for x in lines if not fld or f" {fld.name} = " in x]
    out.append(_doc_ref(per.name, reg.name))
    return "\n".join(x for x in out if x)


@tool(WRITE)
def reg_write(name: str, value: str) -> str:
    """Write a peripheral register or a single field ('GPIOD.ODR.ODR12', value 1), then read it back.

    A field write reads the register, changes the field and writes it back, so it can race with the running firmware and can clear
    write-1-to-clear flags next to it. For experiments only: the lasting fix belongs in the source.
    """
    s = _svd(True)
    per, reg, fld = s.find(name)
    if reg is None:
        return "Error: name a register, not a whole peripheral"
    v = int(value, 0)
    if (why := guard.check_write(reg.address, reg.size // 8, s, _arch())):
        return f"Error: refused, {why}."
    _halts_for_reads()
    t, n = tgt(), reg.size // 8
    if fld:
        if not 0 <= v < 1 << fld.width:
            return f"Error: {fld.name} is {fld.width} bits wide"
        if reg.read_side_effect:
            return f"Error: a field write has to read {reg.full_name} first, and {reg.read_side_effect}. Write the whole register instead."
        old = int.from_bytes(t.read(reg.address, n), "little")
        v = old & ~(((1 << fld.width) - 1) << fld.lsb) | (v << fld.lsb)
    if not 0 <= v < 1 << reg.size:
        return f"Error: {reg.full_name} is {reg.size} bits wide"
    t.write(reg.address, v.to_bytes(n, "little"))
    if reg.read_side_effect or "write-only" in reg.access:
        return f"Wrote {v:#x} to {reg.full_name}. Not read back."
    back = int.from_bytes(t.read(reg.address, n), "little")
    return "\n".join([f"Wrote {v:#x} to {reg.full_name}; it reads {back:#x}." + ("" if back == v else
                      " That differs: check that the peripheral's clock is on and which bits are read-only.")] + svdmod.decode(reg, back))


@tool()
def var_read(expression: str, depth: int = 2) -> str:
    """Read a global or static C variable with its type: 'g_state', 'rx.buf[3]', 'head->next->len', '*(pxCurrentTCB)', '(my_t *)0x20001000'.

    Local variables are not available. Without debug information in the ELF, use mem_read with the symbol name.
    """
    e, t = _elf(True), tgt()
    _halts_for_reads()
    addr, ty, bits = e.evaluate(expression, t.read)
    text = e.render(addr, ty, t.read, bits, max(1, min(depth, 4)))
    return text if ty.kind in ("struct", "union") else f"{expression} ({ty.label()} at {addr:#010x}) = {text}"


@tool(record=False)
def symbol_lookup(query: str) -> str:
    """Turn an address into function, file and line, or find symbols whose name contains some text. Works without a board."""
    e = _elf(True)
    try:
        return e.where(int(query, 0))
    except ValueError:
        pass
    hits = [(n, *v) for n, v in e.symbols.items() if query.lower() in n.lower()]
    hits.sort(key=lambda h: (h[0].lower() != query.lower(), len(h[0])))
    return "\n".join(f"{a:#010x} {size:6d} {kind:6} {n}" for n, a, size, kind in hits[:40]) or f"No symbol contains '{query}'."


# ---- diagnosis ----------------------------------------------------------------------------

@tool()
def fault_report() -> str:
    """Explain a crash: which fault, the address involved, the registers at the time, and the function and line.

    The CPU must be halted. If the board has hung, call target_control('halt') and then this, before any reset wipes the evidence.
    """
    t = tgt()
    if t.state() != "halted":
        return "The CPU is running, so there may be no crash. If the board seems hung, halt it with target_control('halt') and call this again."
    return _arch().fault_report(t, _elf(), _svd())


@tool()
def irq_report() -> str:
    """List enabled, pending and active interrupts with their priorities and handlers, and flag common mistakes.

    Finds enabled interrupts with no handler, priority grouping that blocks preemption, and FreeRTOS calls from interrupts that are
    too urgent to make them.
    """
    _halts_for_reads()
    a = _arch()
    if a.machine != "arm":
        _may_halt()  # its interrupt registers can only be read while stopped
    return a.irq_report(tgt(), _elf(), _svd())


@tool()
def crash_log_decode(text: str = "", log_file: str = "") -> str:
    """Turn a crash printed on the serial port into functions, files and lines. Needs the ELF, but no probe and no board.

    Understands ESP-IDF panics ("Guru Meditation Error", with its Backtrace or its stack memory) on every ESP32 chip, and looks up the
    code addresses in any other crash dump (Zephyr, NuttX, vendor HALs). Paste the whole dump as text, or give a log file.
    """
    if log_file:
        p = profile.resolve(log_file)
        if not p.exists():
            return f"Error: {p} does not exist"
        text = p.read_text(errors="replace")[-200_000:]
    if not text.strip():
        return "Error: give the crash dump as text, or log_file"
    e = _elf(True)
    return crashlog.decode(text, e, archmod.pick(e), _svd())


@tool()
def rtos_report(hold: bool = False) -> str:
    """Show every FreeRTOS or Zephyr task: state, priority, what it waits for and who holds that, unused stack, and its call chain.

    Flags deadlocks, priority inversion, starvation and nearly full stacks. hold=true stops the CPU for a moment to get a
    consistent picture, which is needed only if the kernel keeps changing while it is read.
    """
    if hold:
        _may_halt()
    _halts_for_reads()
    return rtos.report(tgt(), _elf(True), profile.load().get("rtos"), hold or not tgt().live_reads, _arch())


@tool()
def cpu_profile(samples: int = 200, seconds: float = 5, may_halt: bool = False) -> str:
    """Show which functions the CPU spends its time in, by sampling the program counter. Also shows how much of the time it sleeps."""
    if may_halt or not tgt().live_reads:
        _may_halt()
    return bench.profile(tgt(), _elf(), max(10, min(samples, 2000)), max(0.5, min(seconds, 30)), may_halt)


@tool()
def power_report() -> str:
    """Show the sleep mode the CPU will use, which peripheral clocks are on, and the clock and power controller settings. Fullest on STM32."""
    _halts_for_reads()
    return bench.power_report(tgt(), _svd())


@tool()
def pin_state(pin: str) -> str:
    """Show how an STM32 pin (PA5) is really configured now: mode, alternate function, pull, level, and whether its port has a clock."""
    _halts_for_reads()
    return bench.pin_state(tgt(), _svd(True), pin)


# ---- signals over time --------------------------------------------------------------------

def _signals(c: signals.Capture, decode: str = "") -> str:
    text = signals.report(c, decode)
    evidence.attach("signals", c.data())
    return "\n".join([text] + c.notes)


@tool()
def signal_record(names: list[str], seconds: float = 2, may_halt: bool = False) -> str:
    """Record how signals change over time through the debug probe alone, with no logic analyzer. debug_map can then draw them as waves.

    names: up to 8 of: a variable ('g_state', 'pid.error'), an STM32 pin ('PA5'), a register or field ('TIM2.CNT'), 'running task'
    (FreeRTOS, Zephyr), or 'holder of g_lock' (which task holds a FreeRTOS mutex). Good for what changes over milliseconds or slower. For buses and other fast pins, see signal_load.
    Over a GDB server each sample stops the CPU briefly: that needs may_halt=true.
    """
    t = tgt()
    if not t.live_reads:
        _may_halt()
        if not may_halt:
            return ("Error: this connection stops the CPU for each sample, hundreds of times. Call again with may_halt=true if that is safe on "
                    "this board, or connect through pyOCD.")
    return _signals(signals.record(t, _elf(), _svd(), names, max(0.05, min(seconds, 30))))


@tool()
def signal_load(source: str, sample_rate_hz: float = 0, channels: dict[str, str] | None = None, decode: str = "", oldest: int = 0,
                start_ms: float = 0, end_ms: float = 0) -> str:
    """Load signals that were sampled at a steady rate, to analyse them and draw them as waves in debug_map.

    source is one of:
      an array in the firmware, 'g_adc_buf': samples that DMA or a timer stored. This turns the chip into its own logic analyzer or scope.
        sample_rate_hz is needed. channels: {"SDA": "bit 7"} for one pin of a sampled port, {"VBAT": "every 2 from 1"} for interleaved ADC
        channels, or nothing for the plain values. oldest: index of the oldest sample, for a ring buffer.
      a VCD or CSV file from PulseView, Saleae Logic or a scope. channels renames and picks: {"SDA": "D1"}.
    decode: 'i2c scl=SCL sda=SDA' or 'uart rx=RX baud=115200' lists the transfers and finds errors.
    """
    e = _elf()
    picks = channels or {}
    if e and re.match(r"\w+", source) and re.match(r"\w+", source)[0] in e.symbols and not re.search(r"\.(vcd|csv|txt)$", source, re.I):
        _halts_for_reads()
        return _signals(signals.from_buffer(tgt(), e, source, sample_rate_hz, picks, oldest), decode)
    p = profile.resolve(source)
    if not p.is_file():
        return f"Error: {source} is neither an array in the firmware nor a file"
    return _signals(signals.from_file(p, picks, sample_rate_hz, start_ms / 1e3, end_ms / 1e3), decode)


# ---- talking to the firmware --------------------------------------------------------------

@tool(RUN)
def rtt_read(channel: int = 0, max_bytes: int = 4000) -> str:
    """Read new log output from SEGGER RTT, if the firmware uses it. Works with any probe, not only J-Link."""
    _halts_for_reads()
    data = bench.Rtt(tgt(), _elf()).read(channel, max(1, min(max_bytes, 16000)))
    return data.decode(errors="replace") or "(nothing new)"


@tool(WRITE)
def rtt_write(text: str, channel: int = 0) -> str:
    """Send text to the firmware over an RTT down channel. The firmware acts on it, so know what the command does."""
    if guard.read_only():
        return "Error: refused, the plugin is in read-only mode."
    _halts_for_reads()
    data = text.encode()
    n = bench.Rtt(tgt(), _elf()).write(channel, data)
    return f"Sent {n} of {len(data)} bytes."


@tool(record=False)
def serial_ports() -> str:
    """List serial ports on this computer. Most ST-Link boards add one, wired to a UART on the chip."""
    from serial.tools import list_ports
    return "\n".join(f"{p.device}: {p.description} [{p.hwid}]" for p in list_ports.comports()) or "No serial ports found."


@tool(WRITE)
def serial_exchange(send: str = "", seconds: float = 2, wait_for: str = "", port: str = "", baud: int = 0) -> str:
    """Listen on the board's serial port, optionally sending text first (end it with \\n if the firmware expects a line).

    Stops early once wait_for appears. Works for firmware logs and for a Linux or U-Boot console. What you send is acted on by the board.
    """
    p = profile.load()
    port = port or p.get("serial_port") or ""
    if not port:
        return "Error: no serial port is set. See serial_ports, then set `serial_port` in the board profile."
    if send and guard.read_only():
        return "Error: refused, the plugin is in read-only mode."
    out = bench.serial_exchange(port, baud or p.get("serial_baud") or 115200, send.encode(), max(0.1, min(seconds, 60)), wait_for)
    text = out.decode(errors="replace")
    if not text:
        return "(nothing received)"
    if text.count("\ufffd") > len(text) / 5:
        text += "\n(Mostly unreadable: the baud rate is probably wrong, or the chip's clock is not what the firmware assumes.)"
    return text[-12000:]


@tool(WRITE)
def linux_console_run(command: str, seconds: float = 10) -> str:
    """Run one shell command on an embedded Linux board over its serial console, and get its output and exit status.

    Needs a logged-in shell prompt: if there is a login prompt, a U-Boot prompt or a booting kernel, use serial_exchange to deal with
    that first. When the board has a network connection, SSH is faster.
    """
    p = profile.load()
    if guard.read_only():
        return "Error: refused, the plugin is in read-only mode."
    if not p.get("serial_port"):
        return "Error: no serial port is set. See serial_ports, then set `serial_port` in the board profile."
    text, status = bench.console_run(p["serial_port"], p.get("serial_baud") or 115200, command, max(1, min(seconds, 120)))
    text = text[-12000:]
    if status is None:
        hint = " It looks like a login prompt." if "login:" in text[-200:] else ""
        return f"The command did not finish in {seconds:g} s, or this is not a shell prompt.{hint} Last output:\n{text or '(nothing received)'}"
    return f"exit status {status}\n{text}"


@tool(WRITE)
def flash_program(image: str = "") -> str:
    """Erase the sectors an image needs, program it, and check it. Default image: the ELF in the board profile. This replaces the firmware on the board."""
    if guard.read_only():
        return "Error: refused, the plugin is in read-only mode."
    _may_halt()
    t = tgt()
    path = profile.resolve(image or profile.load().get("elf"))
    if path is None or not path.exists():
        return f"Error: no image to flash ({path})"
    if not isinstance(t, backends.PyocdTarget):
        return ("Error: flashing goes through the pyocd backend. With a GDB server, use its own tool, for example: "
                + {"xtensa": "idf.py flash", "riscv": "idf.py flash (ESP32 chips), or the chip vendor's tool", "avr": f"avrdude ... -U flash:w:{path}:e"}
                .get(_arch().machine, f"STM32_Programmer_CLI -c port=SWD -w {path} -v -rst"))
    if path.suffix.lower() not in (".elf", ".axf", ".out", ".hex"):
        return "Error: use an ELF or HEX file. A .bin has no address, and guessing one can overwrite a bootloader."
    if path.suffix.lower() != ".hex":
        for seg in elfmod.load(path).elf.iter_segments("PT_LOAD"):
            if seg["p_filesz"] and 0x1FF00000 <= seg["p_paddr"] <= 0x1FFFFFFF:
                return "Error: refused, this image writes option bytes or one-time-programmable memory. Do that by hand with the vendor tool."
    t.halt()
    t.flash(path)
    t.reset(True)
    note = _image_mismatch(t, elfmod.load(path)) if path.suffix.lower() != ".hex" else ""
    t.resume()
    return f"Programmed {path.name} and restarted the board. {note}"


# ---- showing the result ---------------------------------------------------------------------

@tool(RUN, record=False)
def debug_map(title: str, steps: list[debugmap.Step], fix: str = "", fix_check: list[str] | None = None, name: str = "root-cause") -> str:
    """Draw the way from the symptom to the root cause as a graph, in an HTML file for the user, and return it as text too.

    Each step has: id; kind (symptom, finding, cause, ruled_out, open = not checked yet); text, one short sentence; explains, the ids
    of the steps it is a reason for (all but the symptom); evidence, a list of:
      "P3: BFAR=0xc0000002"   words copied exactly from the answer numbered [P3] ("D2: ..." for a manual)
      "main.c:93"             a line of the source
      "user: it freezes after ten minutes"   what the user reported
    A finding without evidence is drawn as assumed. title is the verdict in one sentence. fix_check cites readings taken after the fix.
    Task, call chain, interrupt and signal drawings are added from the cited reports. Quote a line with its time ("at 12.3 ms") to mark it. Calling again with the same name updates the file.
    """
    d = profile.bench_dir(create=True) / "reports"
    d.mkdir(exist_ok=True)
    f = d / f"{re.sub(r'[^a-z0-9]+', '-', name.lower()).strip('-')[:60] or 'root-cause'}.html"
    kept = f.with_suffix(".json")
    m = debugmap.check(title, steps, fix, fix_check or [], _elf(), json.loads(kept.read_text(encoding="utf-8")) if kept.exists() else None)
    cited = {q.code["cited"]: {"ref": q.ref, "quote": q.quote, "code": q.code} for n in m.nodes for q in n.proof if q.code}
    kept.write_text(json.dumps(cited), encoding="utf-8")
    p = profile.load()
    f.write_text(views.page(m, " · ".join(p[k] for k in ("board", "chip") if p.get(k))), encoding="utf-8")
    return f"{debugmap.as_text(m)}\n\nDrawn in {f}"


def main() -> None:
    server.run("stdio")


if __name__ == "__main__":
    main()
