"""The notebook: what each tool answered, numbered, so that a later claim can point at the reading behind it.

Entries stay in the project's .probewise folder. Board readings are P1, P2, …; answers from the manuals are D1, D2, …
"""
from __future__ import annotations

import json
import re
import time

from . import profile

KEEP, KEEP_CAPTURES, MAX_TEXT = 300, 30, 20_000
_attached: dict = {}
_known: dict = {}  # file -> (size, last id), so that numbering doesn't re-read the file


def attach(kind: str, data) -> None:
    """Called while a tool runs, to keep the data behind its text for drawing."""
    _attached[kind] = data


def begin() -> None:
    _attached.clear()


def _file(series: str, create: bool = False):
    return profile.bench_dir(create) / {"P": "readings.jsonl", "D": "lookups.jsonl"}[series]


def _load(series: str) -> list[dict]:
    f = _file(series)
    out = []
    for line in f.read_text(encoding="utf-8").splitlines() if f.exists() else ():
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            pass  # a line cut short by a killed process
    return out


def add(series: str, tool: str, args: dict, text: str, more: dict | None = None) -> str:
    """Store one answer and return its number."""
    f = _file(series, create=True)
    size = f.stat().st_size if f.exists() else 0
    if _known.get(f, (None,))[0] == size:
        last = _known[f][1]
    else:
        old = _load(series)
        last = max((int(e["id"][1:]) for e in old), default=0)
        if len(old) > KEEP * 1.3:
            f.write_text("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in old[-KEEP:]), encoding="utf-8")
    if "signals" in _attached:  # too big for the log: a file of its own
        folder = f.parent / "captures"
        folder.mkdir(exist_ok=True)
        (folder / f"{series}{last + 1}.json").write_text(json.dumps(_attached.pop("signals")), encoding="utf-8")
        _attached["capture"] = True
        for old in sorted(folder.glob("*.json"), key=lambda p: p.stat().st_mtime)[:-KEEP_CAPTURES]:
            old.unlink()
    e = {"id": f"{series}{last + 1}", "time": time.strftime("%Y-%m-%d %H:%M:%S"), "tool": tool,
         "args": {k: v for k, v in args.items() if v not in ("", None)}, "text": text[:MAX_TEXT], **(more or {}), **_attached}
    # The leading newline closes a line that a killed process may have left open.
    with f.open("a", encoding="utf-8") as h:
        h.write(("\n" if size and size != _known.get(f, (None,))[0] else "") + json.dumps(e, ensure_ascii=False) + "\n")
    _known[f] = (f.stat().st_size, last + 1)
    if (last + 1) % KEEP == 0:
        _known.pop(f)  # re-read, and trim if needed, next time
    return e["id"]


def get(eid: str) -> dict:
    for e in reversed(_load(eid[0])):
        if e["id"] == eid:
            return e
    raise ValueError(f"There is no reading {eid}. Cite the number shown at the end of a tool's answer, such as [P3].")


def capture(entry: dict) -> dict | None:
    """The signals behind a reading, if it has any and they are still there."""
    f = profile.bench_dir() / "captures" / f"{entry['id']}.json"
    return json.loads(f.read_text(encoding="utf-8")) if entry.get("capture") and f.exists() else None


def squash(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()
