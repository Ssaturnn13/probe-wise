"""RTOS awareness: what every task is doing, what it waits for, and who holds it up.

Kernel structures are read through the firmware's own debug information, so this follows
the kernel version and configuration that were actually built.
"""
from __future__ import annotations

import struct
from dataclasses import asdict, dataclass, field

from . import evidence
from .arch import Arch
from .backends import Target
from .elf import Elf


class Torn(RuntimeError):
    """The kernel changed its lists while they were being read."""


@dataclass
class Task:
    addr: int
    name: str
    prio: int
    state: str
    urgent_low: bool = False  # Zephyr: a lower number is more urgent
    base_prio: int | None = None
    waits_on: int | None = None
    waits_text: str = ""
    owner: int | None = None  # task that holds what this one waits for
    stack_size: int | None = None
    stack_min_free: int | None = None
    stack_free_now: int | None = None
    core: int | None = None  # the only core it may run on
    on: int | None = None  # the core it runs on now
    where: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def beats(self, other: "Task") -> bool:
        return self.prio < other.prio if self.urgent_low else self.prio > other.prio


class Snapshot:
    """Reads RAM in 256-byte blocks and remembers them, so one report costs few probe transfers
    and its pieces are close together in time."""

    def __init__(self, t: Target, arch: Arch):
        self.t, self.arch = t, arch
        self.blocks: dict[int, bytes | None] = {}

    def read(self, addr: int, length: int) -> bytes:
        if not self.arch.is_ram(addr):
            return self.t.read(addr, length)
        out = b""
        for base in range(addr & ~255, addr + length, 256):
            if base not in self.blocks:
                try:
                    self.blocks[base] = self.t.read(base, 256)
                except Exception:
                    self.blocks[base] = None  # runs past the end of RAM
            b = self.blocks[base]
            if b is None:
                return self.t.read(addr, length)
            out += b
        off = addr & 255
        return out[off:off + length]

    def u32(self, addr: int) -> int:
        return struct.unpack("<I", self.read(addr, 4))[0]

    def cstring(self, addr: int, limit: int) -> str:
        return self.read(addr, limit).split(b"\0")[0].decode(errors="replace")


def detect(elf: Elf) -> str | None:
    if "pxCurrentTCB" in elf.symbols or "pxCurrentTCBs" in elf.symbols:
        return "freertos"
    if "_kernel" in elf.symbols and "z_cstart" in elf.symbols:
        return "zephyr"
    if "_tx_thread_created_ptr" in elf.symbols:
        return "threadx"
    return None


def _fill(t: Target, start: int, size: int, byte: int) -> int:
    """How many bytes from the far end of a stack still hold the fill pattern."""
    n = 0
    while n < size:
        chunk = t.read(start + n, min(256, size - n))
        k = next((i for i, b in enumerate(chunk) if b != byte), len(chunk))
        n += k
        if k < len(chunk):
            break
    return n


# ---- FreeRTOS -----------------------------------------------------------------------------

class FreeRtos:
    def __init__(self, t: Target, elf: Elf):
        self.t, self.elf = t, elf
        self.tcb = elf.type_named("tskTaskControlBlock", "TCB_t")
        self.list_t = elf.type_named("xLIST", "List_t")
        self.item_t = elf.type_named("xLIST_ITEM", "ListItem_t")
        self.queue = elf.type_named("QueueDefinition", "Queue_t")
        if not (self.tcb and self.list_t and self.item_t):
            raise ValueError("The kernel was built without debug information. Build FreeRTOS with -g too.")

    def var(self, name: str) -> int:
        return self.t.u32(self.elf.symbols[name][0])

    def off(self, ty, *path) -> int:
        o = 0
        for p in path:
            m = ty.members[p]
            o, ty = o + m[0], m[1]
        return o

    def _list(self, head: int) -> list[int]:
        """Owners of the items in a List_t."""
        n = self.t.u32(head + self.off(self.list_t, "uxNumberOfItems"))
        if n > 256:
            raise Torn(f"list at {head:#010x} claims {n} items")
        end = head + self.off(self.list_t, "xListEnd")
        nxt = self.off(self.item_t, "pxNext")
        own = self.off(self.item_t, "pvOwner")
        out, cur = [], self.t.u32(end + nxt)
        while cur != end:
            if len(out) >= n or not cur:
                raise Torn(f"list at {head:#010x} does not close")
            out.append(self.t.u32(cur + own))
            cur = self.t.u32(cur + nxt)
        if len(out) != n:
            raise Torn(f"list at {head:#010x} changed while reading")
        return out

    def handles(self) -> dict[int, str]:
        """Kernel objects by address, named after the global variable that holds them."""
        self.elf.evaluate("xTickCount", self.t.read)  # fills the variable index
        out: dict[int, str] = {}
        for name, (addr, die) in self.elf._vars.items():
            ty = self.elf._type(die.get_DIE_from_attribute("DW_AT_type"))
            if ty.kind == "pointer" and ty.target and ty.target.name in ("QueueDefinition", "EventGroupDef_t", "StreamBufferDef_t"):
                v = self.t.u32(addr)
                if v:
                    out.setdefault(v, name)
        return out

    def tasks(self) -> list[Task]:
        t, elf, tcb = self.t, self.elf, self.tcb
        smp = "pxCurrentTCBs" in elf.symbols
        cur_addr = elf.symbols["pxCurrentTCBs" if smp else "pxCurrentTCB"][0]
        cores = elf.symbols["pxCurrentTCBs"][1] // 4 if smp else 1
        running = [t.u32(cur_addr + 4 * i) for i in range(cores)]
        if not any(running):
            raise ValueError("No task exists yet: the scheduler has not started. If main() should have started it by now, see fault_report.")
        found: dict[int, str] = {}
        ready_addr, ready_ty = elf.variable("pxReadyTasksLists")
        lsize = self.list_t.size
        for p in range(ready_ty.count):
            for a in self._list(ready_addr + p * lsize):
                found[a] = "ready"
        for name, st in (("xDelayedTaskList1", "blocked (timeout)"), ("xDelayedTaskList2", "blocked (timeout)"),
                         ("xSuspendedTaskList", "blocked forever or suspended"), ("xPendingReadyList", "ready (scheduler locked)"),
                         ("xTasksWaitingTermination", "deleted")):
            if name in elf.symbols:
                addr, size, _ = elf.symbols[name]
                for head in range(addr, addr + max(size, 1), lsize):  # ESP-IDF keeps one pending list per core
                    for a in self._list(head):
                        found.setdefault(a, st)
        for r in running:
            found[r] = "RUNNING"
        total = self.var("uxCurrentNumberOfTasks")
        if len(found) != total:
            raise Torn(f"found {len(found)} tasks, the kernel counts {total}")
        names = self.handles()
        tick = self.var("xTickCount")
        out = []
        for a, st in found.items():
            f = lambda m: t.u32(a + self.off(tcb, m))
            raw = t.read(a + self.off(tcb, "pcTaskName"), tcb.members["pcTaskName"][1].size)
            task = Task(a, raw.split(b"\0")[0].decode(errors="replace"), f("uxPriority"), st)
            if "uxBasePriority" in tcb.members:
                task.base_prio = f("uxBasePriority")
            if a in running:
                task.on = running.index(a)
            if "xCoreID" in tcb.members:
                task.core = c if (c := f("xCoreID")) < cores else None
            stack, top = f("pxStack"), f("pxTopOfStack")
            size = None
            if "pxEndOfStack" in tcb.members:
                size = (f("pxEndOfStack") - stack + 8) & ~7
            task.stack_size = size
            task.stack_min_free = _fill(t, stack, size or 65536, 0xA5)
            if st != "RUNNING":
                task.stack_free_now = top - stack
                if top < stack:
                    task.notes.append("its stack pointer is BELOW its stack: overflow")
                task.where = t.arch.task_where(t, elf, top, stack + size if size else None)
            if task.stack_min_free < 4:
                task.notes.append("its stack has been used to the last word: treat it as overflowed")
            box = t.u32(a + self.off(tcb, "xEventListItem") + self.off(self.item_t, "pxContainer" if "pxContainer" in self.item_t.members else "pvContainer"))
            if box and not st.startswith("ready"):
                self._waiting(task, box, names)
            elif "ucNotifyState" in tcb.members and st.startswith("blocked"):
                n = tcb.members["ucNotifyState"][1]
                states = t.read(a + self.off(tcb, "ucNotifyState"), max(1, n.size))
                if 1 in states:
                    task.waits_text = f"a task notification (index {states.index(1)})"
            if st == "blocked (timeout)":
                wake = t.u32(a + self.off(tcb, "xStateListItem") + self.off(self.item_t, "xItemValue"))
                left = (wake - tick + 0x80000000 & 0xFFFFFFFF) - 0x80000000
                task.state = f"blocked, wakes in {left} ticks" if left > 0 else "blocked, about to wake"
            elif st.startswith("blocked forever"):
                task.state = "blocked forever" if task.waits_text else "suspended"
            out.append(task)
        return out

    def _waiting(self, task: Task, box: int, names: dict[int, str]) -> None:
        if not self.queue:
            return
        for side in ("xTasksWaitingToReceive", "xTasksWaitingToSend"):
            q = box - self.off(self.queue, side)
            known = names.get(q)
            try:
                head = self.t.u32(q + self.off(self.queue, "pcHead"))
                length = self.t.u32(q + self.off(self.queue, "uxLength"))
                count = self.t.u32(q + self.off(self.queue, "uxMessagesWaiting"))
                item = self.t.u32(q + self.off(self.queue, "uxItemSize"))
            except Exception:
                continue
            if not known and not (0 < length < 0x10000 and count <= length and item < 0x10000):
                continue
            label = known or (self.elf.where(q) if self.elf.object_at(q) else f"object at {q:#010x}")
            task.waits_on = q
            if item == 0 and head == 0:
                holder = self.t.u32(q + self.off(self.queue, "u", "xSemaphore", "xMutexHolder"))
                task.waits_text, task.owner = f"mutex {label}", holder or None
            elif item == 0:
                task.waits_text = f"semaphore {label} (count {count}/{length})"
            else:
                task.waits_text = f"{'data in' if side.endswith('Receive') else 'space in'} queue {label} ({count}/{length} full)"
            return
        base = names.get(box) or next((n for a, n in names.items() if 0 < box - a <= 16), None)
        task.waits_text = f"event group or stream buffer {base or f'near {box:#010x}'}"

    def summary(self) -> str:
        v = lambda n: self.var(n) if n in self.elf.symbols else None
        s = f"FreeRTOS, tick {v('xTickCount')}"
        if v("xSchedulerRunning") == 0:
            s += ", scheduler NOT started"
        if "uxSchedulerSuspended" in self.elf.symbols:
            addr, size, _ = self.elf.symbols["uxSchedulerSuspended"]
            for i in range(max(size, 4) // 4):
                if n := self.t.u32(addr + 4 * i):
                    s += f", scheduler SUSPENDED{f' on core {i}' if size > 4 else ''} (depth {n}): no task switch can happen"
        return s


# ---- Zephyr -------------------------------------------------------------------------------

class Zephyr:
    STATES = ((1 << 3, "dead"), (1 << 4, "suspended"), (1 << 1, "pending"), (1 << 2, "sleeping"), (1 << 7, "ready"))

    def __init__(self, t: Target, elf: Elf):
        self.t, self.elf = t, elf
        self.kernel, self.kt = elf.variable("_kernel")
        self.th = elf.type_named("k_thread")
        if "threads" not in self.kt.members:
            raise ValueError("This Zephyr build can't list its threads. Set CONFIG_THREAD_MONITOR=y, and also CONFIG_THREAD_NAME=y, "
                             "CONFIG_THREAD_STACK_INFO=y and CONFIG_INIT_STACKS=y for names and stack use. CONFIG_DEBUG_THREAD_INFO=y helps too.")

    def _get(self, base: int, ty, *path) -> int:
        addr = base
        for p in path:
            o, ty, _ = ty.members[p]
            addr += o
        return int.from_bytes(self.t.read(addr, min(ty.size, 4)), "little", signed=ty.kind == "base" and ty.encoding in (5, 6))

    def tasks(self) -> list[Task]:
        t, elf, th = self.t, self.elf, self.th
        cpus_off, cpus_ty, _ = self.kt.members["cpus"]
        cur = {self._get(self.kernel + cpus_off + i * cpus_ty.target.size, cpus_ty.target, "current") for i in range(cpus_ty.count)}
        a = self._get(self.kernel, self.kt, "threads")
        if not a:
            raise ValueError("The thread list is empty: the kernel has not started yet.")
        base = th.members["base"][1]
        out, seen = [], set()
        while a:
            if a in seen or len(seen) > 256:
                raise Torn("the thread list loops")
            seen.add(a)
            name = ""
            if "name" in th.members:
                name = t.read(a + th.members["name"][0], th.members["name"][1].size).split(b"\0")[0].decode(errors="replace")
            obj = elf.object_at(a)
            name = name or (obj[2] if obj else f"thread {a:#010x}")
            bits = self._get(a, th, "base", "thread_state")
            state = "RUNNING" if a in cur else next((s for b, s in self.STATES if bits & b), f"state {bits:#x}")
            task = Task(a, name, self._get(a, th, "base", "prio"), state, urgent_low=True)
            sp, where = 0, []
            if a not in cur and state != "dead":
                try:
                    sp, where = t.arch.zephyr_where(t, elf, lambda *path: self._get(a, th, *path), self._end(a))
                except KeyError:
                    pass
            if "stack_info" in th.members:
                si = th.members["stack_info"][1]
                start, size = self._get(a, th, "stack_info", "start"), self._get(a, th, "stack_info", "size")
                task.stack_size = size - (self._get(a, th, "stack_info", "delta") if "delta" in si.members else 0)
                skip = 4 if t.read(start, 4) == b"\xf0\xf0\xf0\xf0" else 0  # the marker that CONFIG_STACK_SENTINEL puts there
                n = _fill(t, start + skip, size - skip, 0xAA)
                if n or t.read(start, 4) != b"\0\0\0\0":  # all zero means CONFIG_INIT_STACKS is off
                    task.stack_min_free = n
                    if n < 4 and not name.startswith("idle"):
                        task.notes.append("its stack has been used to the last word, or CONFIG_INIT_STACKS is off")
                if a not in cur and sp:
                    task.stack_free_now = sp - start
            task.where = where
            if "pended_on" in base.members and state == "pending":
                self._waiting(task, self._get(a, th, "base", "pended_on"))
            out.append(task)
            a = self._get(a, th, "next_thread")
        return out

    def _end(self, a: int) -> int | None:
        if "stack_info" not in self.th.members:
            return None
        return self._get(a, self.th, "stack_info", "start") + self._get(a, self.th, "stack_info", "size")

    def _waiting(self, task: Task, wq: int) -> None:
        if not wq:
            return
        task.waits_on = wq
        obj = self.elf.object_at(wq)
        if not obj:
            task.waits_text = f"object at {wq:#010x}"
            return
        name = obj[2]
        try:
            addr, ty = self.elf.variable(name)
        except KeyError:
            task.waits_text = name
            return
        kind = {"k_mutex": "mutex", "k_sem": "semaphore", "k_msgq": "message queue", "k_condvar": "condition variable", "k_event": "event",
                "k_queue": "queue", "k_fifo": "fifo", "k_poll_event": "poll"}.get(ty.name, ty.name or "object")
        task.waits_text = f"{kind} {name}"
        if ty.name == "k_mutex":
            task.owner = self._get(addr, ty, "owner") or None
        elif ty.name == "k_sem":
            task.waits_text += f" (count {self._get(addr, ty, 'count')}/{self._get(addr, ty, 'limit')})"

    def summary(self) -> str:
        return f"Zephyr, uptime {self.t.u32(self.elf.symbols['curr_tick'][0])} ticks" if "curr_tick" in self.elf.symbols else "Zephyr"


# ---- report -------------------------------------------------------------------------------

def analyse(tasks: list[Task], irq_cost: int = 104) -> list[str]:
    by = {x.addr: x for x in tasks}
    out = []
    done: set[int] = set()
    for x in tasks:
        chain, cur = [], x
        while cur and cur.owner and cur.addr not in {c.addr for c in chain}:
            chain.append(cur)
            cur = by.get(cur.owner)
        if cur and cur.owner and cur.addr in {c.addr for c in chain}:
            ring = chain[[c.addr for c in chain].index(cur.addr):]
            if not done & {c.addr for c in ring}:
                done |= {c.addr for c in ring}
                out.append("DEADLOCK: " + "; ".join(f"{c.name} waits for {c.waits_text}, held by {by[c.owner].name}" for c in ring)
                           + ". Take these locks in the same order everywhere.")
    for x in tasks:
        o = by.get(x.owner) if x.owner else None
        if not o or x.addr in done:
            continue
        if o is x:
            out.append(f"{x.name} waits for {x.waits_text}, which it already holds. A plain mutex can't be taken twice: use a recursive one.")
        elif x.beats(o):
            out.append(f"PRIORITY INVERSION: {x.name} (prio {x.prio}) waits for {x.waits_text}, held by less urgent {o.name} (prio {o.prio}).")
        elif o.waits_text or "blocked" in o.state or o.state in ("sleeping", "pending", "suspended"):
            out.append(f"{x.name} waits for {x.waits_text}, but its holder {o.name} is itself {o.state}.")
    for x in tasks:
        out += [f"{x.name}: {n}" for n in x.notes]
        if x.stack_min_free is not None and 4 <= x.stack_min_free < 64:
            out.append(f"{x.name}: only {x.stack_min_free} bytes of stack were never used. An interrupt's register save needs up to {irq_cost}.")
    run = [x for x in tasks if x.state == "RUNNING"]
    for x in tasks:
        rivals = [r for r in run if x.core is None or r.on is None or r.on == x.core]
        if x.state.startswith("ready") and rivals and all(r.beats(x) for r in rivals) and "idle" not in x.name.lower():
            at = f" on core {x.core}, the only one it may use" if x.core is not None else ""
            out.append(f"{x.name} is ready but {rivals[0].name} (prio {rivals[0].prio}) is running{at}. If this is the same in several snapshots, "
                       f"{x.name} is being starved.")
    return out


def report(t: Target, elf: Elf, which: str | None, hold: bool, arch: Arch) -> str:
    which = (which if which and which != "none" else None) or detect(elf)
    if arch.machine == "avr":
        return "RTOS reports need a 32-bit chip. On AVR, read the kernel's variables with var_read."
    if which == "threadx":
        return ("ThreadX has no summary here yet. Walk it with var_read: _tx_thread_current_ptr, then _tx_thread_created_ptr and "
                "->tx_thread_created_next, reading tx_thread_name, tx_thread_state, tx_thread_priority and tx_thread_suspend_control_block.")
    cls = {"freertos": FreeRtos, "zephyr": Zephyr}.get(which or "")
    if cls is None:
        return "No supported RTOS was found in the ELF (looked for FreeRTOS, Zephyr and ThreadX). Is `elf` the image that is running?"
    def look():
        k = cls(Snapshot(t, arch), elf)
        return k.tasks(), k.summary()

    tasks = last = None
    if hold:
        with t.paused():
            tasks, head = look()
    else:
        for _ in range(4):
            try:
                tasks, head = look()
                break
            except Torn as e:
                last = e
        if tasks is None:
            return (f"The kernel's lists kept changing while they were read ({last}). Call again with hold=true to stop the CPU for a moment, "
                    "if that is safe on this board. If it still fails while stopped, the lists are corrupted.")
    urgent = "lower number = more urgent" if tasks[0].urgent_low else "higher number = more urgent"
    cores = max([x.on or 0 for x in tasks] + [x.core or 0 for x in tasks]) + 1
    out = [f"{head}. {len(tasks)} tasks, {urgent}."]
    for x in sorted(tasks, key=lambda x: x.prio if x.urgent_low else -x.prio):
        prio = f"{x.prio}" + (f" (raised from {x.base_prio})" if x.base_prio is not None and x.base_prio != x.prio else "")
        st = f"  {x.name}: prio {prio}, {x.state}" + (f" on core {x.on}" if cores > 1 and x.on is not None else
                                                    f", core {x.core} only" if cores > 1 and x.core is not None else "")
        if x.waits_text:
            st += f", waiting for {x.waits_text}"
            o = next((y for y in tasks if y.addr == x.owner), None) if x.owner else None
            if x.owner:
                st += f" held by {o.name if o else hex(x.owner)}"
        if x.stack_min_free is not None:
            st += f"; stack never used {x.stack_min_free}{f' of {x.stack_size}' if x.stack_size else ''} bytes"
        elif x.stack_size:
            st += f"; stack {x.stack_size} bytes"
        out.append(st)
        if x.where:
            out.append("      at " + " <- ".join(x.where[:5]))
    finds = analyse(tasks, arch.irq_stack_cost)
    evidence.attach("tasks", [asdict(x) for x in tasks])
    if finds:
        out += ["Problems found:"] + [f"  - {f}" for f in finds]
    if not hold:
        out.append("(Read while the CPU ran, so the tasks were not all sampled at the same instant. Repeat to confirm a finding.)")
    return "\n".join(out)
