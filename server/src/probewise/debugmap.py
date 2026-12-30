"""The debug map: the path from a symptom to its cause, where every step points at something that was really read.

check() decides what the map may claim. The drawing is in views.py.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import NotRequired, TypedDict

from . import evidence, profile
from .elf import Elf

KINDS = ("symptom", "finding", "cause", "ruled_out", "open")
MAX_STEPS = 14


class Step(TypedDict):
    id: str
    kind: str
    text: str
    explains: NotRequired[list[str]]
    evidence: NotRequired[list[str]]


@dataclass
class Proof:
    kind: str  # reading, manual, code or user
    ref: str
    quote: str
    entry: dict | None = None
    code: dict | None = None
    signals: dict | None = None
    mark: dict | None = None  # the moment in the signals that the quote is about: t0, t1 or None, channels


def _mark(quote: str, signals: dict, text: str) -> dict | None:
    """The moment a quote names. An event found by the signal tools knows its length and its channels; else take the time in the text."""
    for ev in signals["events"]:
        if quote in evidence.squash(ev["text"]):
            return ev
    line = next((x for x in text.splitlines() if quote in evidence.squash(x)), "")
    named = [c["name"] for c in signals["channels"] if re.search(rf"(?<!\w){re.escape(c['name'])}(?!\w)", quote) or line.strip().startswith(c["name"] + ":")]
    if m := re.search(r"\bat (-?\d+(?:\.\d+)?) ms", quote):
        t = float(m[1]) / 1e3
        if signals["t0"] - 1e-6 <= t <= signals["t1"] + 1e-6:
            return {"t0": t, "t1": None, "channels": named}
    return {"t0": None, "t1": None, "channels": named} if named else None


@dataclass
class Node:
    id: str
    kind: str
    text: str
    explains: list[str]
    proof: list[Proof]
    layer: int = 0
    main: bool = False  # on the way from the symptom to the cause

    @property
    def assumed(self) -> bool:
        return not self.proof and self.kind != "open"


@dataclass
class Map:
    title: str
    nodes: list[Node]
    fix: str = ""
    fix_proof: list[Proof] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def causes(self) -> list[Node]:
        return [n for n in self.nodes if n.kind == "cause"]

    @property
    def assumed(self) -> list[Node]:
        return [n for n in self.nodes if n.main and n.assumed]

    @property
    def verdict(self) -> str:
        if not self.causes:
            return "Cause not found yet"
        if self.assumed:
            return "Likely cause, not proven"
        return "Cause found"

    @property
    def entries(self) -> list[dict]:
        out = {}
        for p in [p for n in self.nodes for p in n.proof] + self.fix_proof:
            if p.entry:
                out[p.entry["id"]] = p.entry
        return sorted(out.values(), key=lambda e: (e["id"][0] != "P", int(e["id"][1:])))


def _in_kernel(path: Path, elf: Elf) -> bool:
    """Is this file part of the RTOS itself? Goes by where the kernel's own files are, since a user's folder can be called freertos too."""
    roots = {Path(p).parent for p in elf.sources("tasks.c")} & {Path(p).parent for p in elf.sources("queue.c")}
    roots |= {Path(p).parents[1] for p in elf.sources("kernel/sched.c")}
    return any(path.is_relative_to(r) for r in roots)


def find_source(name: str, elf: Elf | None) -> Path | None:
    """The file on this computer. A build made in a container or on another machine recorded a different path, so match the end of it too."""
    root = profile.project_dir()
    name = name.replace("\\", "/")
    known = elf.sources(name) if elf and not Path(name).is_absolute() else []
    if len(known) > 1:
        raise ValueError(f"{name} could be any of {', '.join(known[:4])}. Give more of the path.")
    full = known[0] if known else name
    if Path(full).is_absolute() and Path(full).is_file():
        return Path(full)
    parts = [p for p in full.split("/") if p not in ("", "..", ".")]
    for i in range(len(parts)):
        p = root.joinpath(*parts[i:])
        if p.is_file():
            return p
    return None


def snippet(path: Path, line: int, elf: Elf | None, around: int = 3) -> dict | None:
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    if not 1 <= line <= len(lines):
        return None
    first = max(1, line - around)
    return {"file": path.name, "path": str(path), "line": line, "first": first, "lines": lines[first - 1:line + around],
            "newer": bool(elf and elf.path.exists() and path.stat().st_mtime > elf.path.stat().st_mtime + 1)}


def frames(text: str, elf: Elf | None) -> list[dict]:
    """The first call chain in a fault or crash report, with the source around each line as it is now."""
    m = re.search(r"^(Where it was|Where it is now|Call chain):.*\n((?:  .*\n?)+)", text, re.M)
    if not m or not elf:
        return []
    out = []
    for a, what in re.findall(r"^\s+(0x[0-9a-fA-F]+) (.+)$", m[2], re.M)[:12]:
        f = {"address": a, "what": what}
        src = re.search(r"\(([^():]+):(\d+)\)", what)
        # A caller's address is the return address; its line is right in the text, so look the path up by that line.
        if src:
            at = elf.source_at(int(a, 16))
            try:
                p = find_source(at[0] if at and at[0].endswith(src[1]) else src[1], elf)
            except ValueError:
                p = None
            if p:
                f["code"] = snippet(p, int(src[2]), elf)
                f["library"] = _in_kernel(p, elf)
        out.append(f)
    return out


def task_code(tasks: list[dict], elf: Elf | None) -> None:
    """For each waiting task, the line of the application that made it wait: the first frame outside the kernel, on the way out of it.

    Below the kernel there can be vendor code too: ESP-IDF switches tasks through its own cross-core interrupt.
    """
    if not elf:
        return
    for t in tasks:
        found, been_in_kernel = None, False
        for w in t["where"] if t.get("waits_text") else ():
            src = re.search(r"\(([^():]+):(\d+)\)", w)
            try:
                p = find_source(src[1], elf) if src else None
            except ValueError:
                p = None
            if not p:
                continue
            if _in_kernel(p, elf):
                been_in_kernel = True
            elif found is None or been_in_kernel:
                found = p, int(src[2])
                if been_in_kernel:
                    break
        if found:
            t["code"] = snippet(*found, elf, 1)


def _proof(text: str, elf: Elf | None, before: dict) -> Proof:
    text = text.strip()
    if m := re.match(r"\[?([PD]\d+)\]?\s*(?::\s*(.*))?$", text, re.S):
        e = evidence.get(m[1])
        quote = evidence.squash(m[2] or "").strip('"“”')
        if len(quote) < 4:
            raise ValueError(f"{m[1]} needs the words that prove the step, copied from that answer: \"{m[1]}: BFAR=0xc0000002\"")
        if quote not in evidence.squash(e["text"]):
            raise ValueError(f"\"{quote}\" is not in {m[1]} ({e['tool']}). Copy the words exactly from that answer, or cite another one.")
        sig = evidence.capture(e)
        return Proof("reading" if m[1][0] == "P" else "manual", m[1], quote, entry=e, signals=sig, mark=_mark(quote, sig, e["text"]) if sig else None)
    if m := re.match(r"user\s*:\s*(.+)$", text, re.S | re.I):
        return Proof("user", "user", evidence.squash(m[1]))
    if m := re.match(r"(.+?):(\d+)$", text):
        if text in before:
            return Proof("code", **before[text])
        p = find_source(m[1], elf)
        if not p:
            raise ValueError(f"No source file {m[1]} in the project or among the files of the ELF")
        code = snippet(p, int(m[2]), elf)
        if not code or not evidence.squash(code["lines"][code["line"] - code["first"]]):
            raise ValueError(f"{m[1]} has no code on line {m[2]}")
        code["cited"] = text
        return Proof("code", f"{p.name}:{m[2]}", evidence.squash(code["lines"][code["line"] - code["first"]]), code=code)
    raise ValueError(f"Can't read the evidence \"{text}\". Use \"P3: words from that answer\", \"D2: words from the manual\", \"main.c:93\" or "
                     "\"user: what they reported\".")


def check(title: str, steps: list[dict], fix: str, fix_check: list[str], elf: Elf | None, before: dict | None = None) -> Map:
    """before: the code cited the last time this map was drawn, by citation. Once there is a fix, that code may be gone."""
    title, fix = title.strip(), fix.strip()
    if not title:
        raise ValueError("title is empty. Say in one sentence what is wrong.")
    if not steps:
        raise ValueError("steps is empty")
    if len(steps) > MAX_STEPS:
        raise ValueError(f"{len(steps)} steps are too many to read at a glance. Merge them into {MAX_STEPS} or fewer.")
    before = before if before and fix else {}
    nodes: dict[str, Node] = {}
    for s in steps:
        where = f"Step {s.get('id')!r}: "
        if s["kind"] not in KINDS:
            raise ValueError(f"{where}kind must be one of {', '.join(KINDS)}")
        if s["id"] in nodes:
            raise ValueError(f"{where}this id is used twice")
        if not s["text"].strip():
            raise ValueError(f"{where}text is empty")
        try:
            proof = [_proof(p, elf, before) for p in s.get("evidence") or []]
        except ValueError as e:
            raise ValueError(where + e.args[0]) from None
        nodes[s["id"]] = Node(s["id"], s["kind"], evidence.squash(s["text"]), list(dict.fromkeys(s.get("explains") or [])), proof)
    for n in nodes.values():
        where = f"Step {n.id!r}: "
        for x in n.explains:
            if x not in nodes:
                raise ValueError(f"{where}it explains {x!r}, which is not a step")
            if nodes[x].kind in ("ruled_out", "cause"):
                raise ValueError(f"{where}it explains {x!r}, but that step is {'ruled out' if nodes[x].kind == 'ruled_out' else 'the cause itself'}. "
                                 "If the search goes deeper, make that one a finding.")
        if n.kind == "symptom" and n.explains:
            raise ValueError(f"{where}a symptom is where the map starts, so it explains nothing")
        if n.kind != "symptom" and not n.explains:
            raise ValueError(f"{where}say in `explains` which step this one is a reason for")
        hard = [p for p in n.proof if p.kind != "user"]
        if n.kind == "cause" and not hard:
            raise ValueError(f"{where}a cause needs evidence from the board, the code or a manual. Until there is some, make it 'open'.")
        if n.kind == "ruled_out" and not n.proof:
            raise ValueError(f"{where}cite what rules it out, or make it 'open'")
    if not any(n.kind == "symptom" for n in nodes.values()):
        raise ValueError("Add a step of kind 'symptom': what the user saw go wrong")

    state: dict[str, int] = {}

    def depth(i: str) -> int:
        if state.get(i) == -1:
            raise ValueError(f"The steps explain each other in a circle through {i!r}")
        if i not in state:
            state[i] = -1
            state[i] = 1 + max((depth(x) for x in nodes[i].explains), default=-1)
        return state[i]

    for n in nodes.values():
        n.layer = depth(n.id)
    todo = [n for n in nodes.values() if n.kind == "cause"]
    while todo:
        n = todo.pop()
        if not n.main:
            n.main = True
            todo += [nodes[x] for x in n.explains]

    m = Map(title, list(nodes.values()), fix)
    if m.causes and not any(p.kind == "reading" for n in m.nodes if n.main for p in n.proof):
        raise ValueError("Nothing on the way to the cause was read from the board. Cite a reading (P…), or make the cause 'open'.")
    if fix_check:
        if not fix:
            raise ValueError("fix_check is given without a fix")
        m.fix_proof = [_proof(p, elf, {}) for p in fix_check]
        newest = max((int(p.ref[1:]) for n in m.nodes for p in n.proof if p.kind == "reading"), default=0)
        late = [p for p in m.fix_proof if p.kind == "reading" and int(p.ref[1:]) > newest]
        if not late:
            raise ValueError(f"fix_check must cite a reading taken after the fix, so newer than P{newest}")
    for n in m.assumed:
        m.notes.append(f"Assumed, not read: {n.text}")
    return m


def as_text(m: Map) -> str:
    """The same map for a terminal."""
    label = {"symptom": "SYMPTOM", "finding": "because", "cause": "CAUSE", "ruled_out": "ruled out", "open": "not checked"}
    out, seen = [f"{m.verdict.upper()}: {m.title}"], set()

    def show(n: Node, pre: str, last: bool, top: bool):
        bar = "" if top else pre + ("└─ " if last else "├─ ")
        body = "" if top else pre + ("   " if last else "│  ")
        again = n.id in seen
        seen.add(n.id)
        out.append(f"{bar}{label[n.kind]}: {n.text}" + (" (shown above)" if again else " (assumed)" if n.assumed else ""))
        if again:
            return
        out.extend(f"{body}   {p.ref}: {p.quote}" for p in n.proof)
        kids = sorted((k for k in m.nodes if n.id in k.explains), key=lambda k: (not k.main, k.kind == "open"))
        for i, k in enumerate(kids):
            show(k, body, i == len(kids) - 1, False)

    for n in m.nodes:
        if n.kind == "symptom":
            show(n, "", True, True)
    if m.fix:
        out.append(f"FIX ({'checked on the board' if m.fix_proof else 'not checked on the board yet'}): {m.fix}")
        out += [f"   {p.ref}: {p.quote}" for p in m.fix_proof]
    return "\n".join(out + m.notes)
