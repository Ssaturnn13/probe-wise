"""Draws a debug map as one HTML file that needs no network: the cause graph, then what the board showed."""
from __future__ import annotations

import html
import re
import time

from . import waves
from .debugmap import Map, Proof
from .evidence import squash

W, GAP_X, GAP_Y, PAD = 288, 36, 44, 14
STYLE = """
:root{color-scheme:light dark;--bg:#fff;--soft:#f6f6f6;--ink:#191919;--ink2:#666;--line:#e0e0e0;--edge:#a8a8a8;--red:#dc3c3d;--redbg:#fdf0f0;--green:#0aac23;--greenbg:#eefaf0;--amber:#fbb315;--mark:#ffe9a8}
@media(prefers-color-scheme:dark){:root{--bg:#191919;--soft:#222;--ink:#efefef;--ink2:#a6a6a6;--line:#383838;--edge:#6b6b6b;--redbg:#331d1d;--greenbg:#17301b;--mark:#5c4710}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif}
main{max-width:1080px;margin:0 auto;padding:28px 20px 60px}h1{font-size:25px;line-height:1.3;margin:10px 0 6px;max-width:34em;text-wrap:balance}h2{font-size:17px;margin:38px 0 4px}
p{margin:4px 0 12px;max-width:46em}.sub{color:var(--ink2)}code,pre,.mono{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:13px}
.scroll{overflow-x:auto}.chip{display:inline-flex;align-items:center;gap:7px;font-weight:600}.fix{border-left:4px solid var(--line);padding:2px 0 2px 14px;margin:16px 0}.fix.ok{border-color:var(--green)}
svg{display:block}svg text{font:14px system-ui,-apple-system,"Segoe UI",sans-serif;fill:var(--ink)}svg .k{font-size:12px;fill:var(--ink2);font-weight:600}svg .q{font:12px ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;fill:var(--ink2)}
svg .off{fill:var(--ink2)}svg .ref{fill:var(--ink);font-weight:600}svg a:hover .q{text-decoration:underline}
.box{fill:var(--soft);stroke:var(--line)}.box.cause{fill:var(--redbg);stroke:var(--red);stroke-width:2}.box.fixed{fill:var(--greenbg);stroke:var(--green)}.box.ruled_out,.box.open{fill:var(--bg)}.box.assumed,.box.open{stroke:var(--edge);stroke-dasharray:5 4}
.edge{fill:none;stroke:var(--line);stroke-width:1.5}.edge.main{stroke:var(--ink);stroke-width:2}.edge.bad{stroke:var(--red);stroke-width:2}.edge.dash{stroke-dasharray:5 4}.tip{fill:var(--edge)}.tip.main{fill:var(--ink)}.tip.bad{fill:var(--red)}
table{border-collapse:collapse;width:100%}th{font-weight:600;color:var(--ink2);font-size:13px;text-align:left}th,td{padding:7px 14px 7px 0;border-bottom:1px solid var(--line);vertical-align:top}td.n{white-space:nowrap}
.bar{display:block;width:120px;height:8px;border-radius:4px;background:var(--line);overflow:hidden;margin:7px 0 3px}.bar i{display:block;height:100%;background:var(--ink2);border-radius:0 4px 4px 0}.bar.low i{background:var(--red)}
.src{margin:6px 0 14px;border:1px solid var(--line);border-radius:6px;overflow-x:auto;padding:6px 0;background:var(--soft)}.src div{white-space:pre;padding:0 12px;min-width:max-content}.src .hit{background:var(--mark)}.src b{display:inline-block;width:3.4em;color:var(--ink2);font-weight:400;user-select:none}
.ceil td{border-bottom:2px solid var(--ink);border-top:2px solid var(--ink);font-weight:600;padding:5px 0}ol.chain{list-style:none;padding:0;margin:10px 0}ol.chain>li{border-left:2px solid var(--line);padding:0 0 4px 16px;margin-left:5px}ol.chain>li.hot{border-color:var(--red)}
details{border-bottom:1px solid var(--line);padding:8px 0}summary{cursor:pointer}details pre{overflow-x:auto;background:var(--soft);padding:12px;border-radius:6px;line-height:1.45}
.src:target{outline:2px solid var(--ink)}mark{background:var(--mark);color:inherit}
a{color:inherit}footer{margin-top:40px;color:var(--ink2);font-size:13px}
"""+waves.STYLE+"""@media print{details{break-inside:avoid}}
"""
e = lambda s: html.escape(str(s), quote=True)
ICON = {"symptom": ("!", "--amber", "#0b0b0b"), "cause": ("×", "--red", "#fff"), "fix": ("✓", "--green", "#fff"), "finding": ("", "--ink2", "#fff"),
        "ruled_out": ("–", "--edge", "#fff"), "open": ("?", "--edge", "#fff")}
LABEL = {"symptom": "What went wrong", "finding": "Because", "cause": "Root cause", "ruled_out": "Ruled out", "open": "Not checked yet"}


def _icon(kind: str, x: float = 8, y: float = 8) -> str:
    c, fill, ink = ICON[kind]
    t = f'<text x="{x}" y="{y + 4.5}" text-anchor="middle" style="fill:{ink};font-size:13px;font-weight:700">{c}</text>' if c else ""
    return f'<circle cx="{x}" cy="{y}" r="{8 if c else 5}" style="fill:var({fill})"/>{t}'


def _chip(kind: str, text: str) -> str:
    return f'<span class="chip"><svg width="16" height="16" aria-hidden="true">{_icon(kind)}</svg>{e(text)}</span>'


def _width(s: str) -> float:
    """Width of 14 px sans text, on the safe side: no browser is here to measure it."""
    return sum(4.6 if c in "iljtfrI.,:;'|!()[] " else 12.6 if c in "mwMW@%" else 10 if c.isupper() else 14.5 if ord(c) > 0x2E80 else 8.2 for c in s)


def _wrap(s: str, width: float, measure=_width, most: int = 99) -> list[str]:
    out, cur = [], ""
    for word in s.split():
        while measure(word) > width:  # a long symbol: break it where it stops fitting
            n = next(i for i in range(1, len(word) + 1) if measure(word[:i]) > width) - 1
            if cur:
                out.append(cur)
                cur = ""
            out.append(word[:n])
            word = word[n:]
        if cur and measure(f"{cur} {word}") > width:
            out.append(cur)
            cur = word
        else:
            cur = f"{cur} {word}".strip()
    out.append(cur)
    if len(out) > most:
        out = out[:most]
        out[-1] = out[-1][:-1] + "…"
    return out


def _href(p: Proof) -> str:
    return f"#{p.ref}" if p.entry else "#" + _anchor(p.ref) if p.code else ""


def _box(kind: str, label: str, text: str, proof: list[Proof], assumed: bool, id_: str = "") -> tuple[float, str]:
    """A box with its height and its drawing at 0,0."""
    inner = W - 2 * PAD
    y, out = PAD + 8, []
    out.append(_icon(kind, PAD + 8, y) + f'<text class="k" x="{PAD + 24}" y="{y + 4}">{e(label)}{" · assumed" if assumed else ""}</text>')
    y += 26
    for ln in _wrap(text, inner):
        out.append(f'<text x="{PAD}" y="{y}"{" class=off" if kind in ("ruled_out", "open") else ""}>{e(ln)}</text>')
        y += 19
    for p in proof:
        y += 4
        lines = _wrap(("You reported: " if p.kind == "user" else p.ref + ": ") + p.quote, inner, lambda s: 7.4 * len(s), 3)
        t = "".join(f'<text class="q" x="{PAD}" y="{y + i * 16}">{e(ln)}</text>' for i, ln in enumerate(lines))
        out.append(f'<a href="{e(_href(p))}">{t}</a>' if _href(p) else t)
        y += 16 * len(lines)
        if p.signals and p.mark:
            tall, wave = waves.strip(p.signals, p.mark, PAD, y - 4, inner)
            out.append(wave)
            y += tall + 6
    h = y - 14 + PAD
    cls = "fixed" if kind == "fix" and not assumed else kind
    return h, f'<rect class="box {cls}{" assumed" if assumed else ""}" width="{W}" height="{h}" rx="8"/>' + "".join(out)


def cause_graph(m: Map) -> str:
    """Rows from the symptom down. The path to the cause runs straight down the left; side branches sit to its right."""
    rows: list[list] = [[] for _ in range(max(n.layer for n in m.nodes) + 1)]
    for n in m.nodes:
        rows[n.layer].append(n.id)
    by = {n.id: n for n in m.nodes}
    main = {n.id: n.main for n in m.nodes}
    links = []  # (upper, lower, real lower step) between neighbouring rows; "~" ids hold a place for a link that skips a row
    for n in m.nodes:
        for up in n.explains:
            prev = up
            for r in range(by[up].layer + 1, n.layer):
                ghost = f"~{up}~{n.id}~{r}"
                rows[r].append(ghost)
                main[ghost] = by[up].main and n.main
                links.append((prev, ghost, n))
                prev = ghost
            links.append((prev, n.id, n))
    col: dict[str, float] = {}
    for r, ids in enumerate(rows):
        def want(i, r=r):
            above = [col[a] for a, b, _ in links if b == i]
            return (not main[i], sum(above) / len(above) if above else 0, i.startswith("~"))
        for c, i in enumerate(sorted(ids, key=want)):
            col[i] = c
    boxes = {n.id: _box(n.kind, LABEL[n.kind], n.text, n.proof, n.assumed) for n in m.nodes}
    x = lambda i: 2 + col[i] * (W + GAP_X)
    top, tops, high = 2.0, [], []
    lane: dict[str, int] = {}  # each step with a sideways link gets its own height for it, so that links don't run into each other
    for ids in rows:
        h = max([boxes[i][0] for i in ids if i in boxes] or [10])
        tops.append(top)
        high.append(h)
        sideways = sorted((i for i in ids if any(a == i and col[a] != col[b] for a, b, _ in links)), key=col.get)
        lane.update({i: c for c, i in enumerate(sideways)})
        top += h + max(GAP_Y, 32 + 9 * len(sideways))
    out, tips = [], []

    def bottom(i):
        return tops[by[i].layer] + boxes[i][0] if i in by else None

    def link(a, b, ra, cls, dash):
        xa, xb = x(a) + W / 2, x(b) + W / 2
        ya, yb = bottom(a) if a in by else tops[ra], tops[ra + 1]
        turn = tops[ra] + high[ra] + 16 + 9 * lane.get(a, 0)
        out.append(f'<path class="edge {cls}{" dash" if dash else ""}" d="M{xa} {ya}V{turn}H{xb}V{yb - (7 if b in by else 0)}"/>')
        if b in by:
            tips.append(f'<path class="tip {cls}" d="M{xb - 5} {yb - 9}h10l-5 8z"/>')

    row_of = {i: r for r, ids in enumerate(rows) for i in ids}
    # Side branches first, so that the main path is drawn over them where they share a line.
    for a, b, n in sorted(links, key=lambda q: main[q[0]] and main[q[1]]):
        link(a, b, row_of[a], "main" if main[a] and main[b] else "", n.assumed or n.kind == "open")
    # A ghost row has no box: carry its line through the whole row.
    for i, r in row_of.items():
        if i not in by:
            out.append(f'<path class="edge{" main" if main[i] else ""}" d="M{x(i) + W / 2} {tops[r] - 1}V{tops[r] + 1}"/>')
    for n in m.nodes:
        out.append(f'<g transform="translate({x(n.id)} {tops[n.layer]})">{boxes[n.id][1]}</g>')
    height = tops[-1] + high[-1] + 4
    if m.fix and m.causes:
        c = max(m.causes, key=lambda n: n.layer)
        ok = bool(m.fix_proof)
        h, body = _box("fix", "Fix, checked on the board" if ok else "Fix, not checked on the board yet", m.fix, m.fix_proof, not ok)
        if not ok:
            h, body = _box("open", "Fix, not checked on the board yet", m.fix, [], False)
        xc, y0 = x(c.id), height + GAP_Y - 2
        out.append(f'<path class="edge dash" d="M{xc + W / 2} {tops[c.layer] + boxes[c.id][0]}V{y0}"/><g transform="translate({xc} {y0})">{body}</g>')
        height = y0 + h + 2
    width = 4 + max(col.values()) * (W + GAP_X) + W
    return (f'<div class="scroll"><svg width="{width:.0f}" height="{height:.0f}" aria-label="Cause graph">'
            + "".join(out) + "".join(tips) + "</svg></div>")


def _anchor(ref: str) -> str:
    return "code-" + re.sub(r"\W", "-", ref)


def _code(c: dict | None) -> str:
    if not c:
        return ""
    # Take the shared indent away, so that deep code still fits.
    pad = min((len(s) - len(s.lstrip()) for s in (x.expandtabs(4) for x in c["lines"]) if s.strip()), default=0)
    rows = "".join(f'<div{" class=hit" if c["first"] + i == c["line"] else ""}><b>{c["first"] + i}</b>{e(s.expandtabs(4)[pad:]) or " "}</div>' for i, s in enumerate(c["lines"]))
    note = '<p class="sub">This file is newer than the firmware that was read, so the line may have moved.</p>' if c.get("newer") else ""
    return f'<div class="src mono" id="{_anchor(f"{c["file"]}:{c["line"]}")}">{rows}</div>{note}'


def call_chain(entry: dict) -> str:
    fr = entry.get("frames") or []
    if not fr:
        return ""
    fault = "Where it is now:" not in entry["text"]
    out = [f'<h2>Where the code {"failed" if fault else "was stopped"}</h2><p class="sub">Innermost function first; each was called by the one below it. From {_ref(entry)}.</p><ol class="chain">']
    shown = 0
    for i, f in enumerate(fr):
        code = ""
        if f.get("code") and shown < 3 and (i == 0 or not f.get("library")):
            code = _code(f["code"])
            shown += 1
        out.append(f'<li{" class=hot" if i == 0 and fault else ""}><code>{e(f["what"])}</code>{code}</li>')
    return "".join(out) + "</ol>"


def _ref(entry: dict) -> str:
    return f'<a href="#{e(entry["id"])}">{e(entry["id"])}</a>'


def _rings(tasks: list[dict]) -> tuple[list[list[dict]], list[list[dict]]]:
    """(rings of tasks that wait for each other, chains that lead to a task that isn't waiting for a lock)."""
    by = {t["addr"]: t for t in tasks}
    rings, chains, done = [], [], set()
    for t in tasks:
        path, cur = [], t
        while cur and cur.get("owner") and cur["addr"] not in [p["addr"] for p in path]:
            path.append(cur)
            cur = by.get(cur["owner"])
        if cur and cur in path:
            ring = path[path.index(cur):]
            if not done & {x["addr"] for x in ring}:
                done |= {x["addr"] for x in ring}
                rings.append(ring)
    held = {t["owner"] for t in tasks if t.get("owner")}
    for t in tasks:
        if t["addr"] in done or not t.get("waits_text") or t["addr"] in held:
            continue
        path, cur = [t], by.get(t.get("owner"))
        while cur and cur["addr"] not in done and cur not in path:
            path.append(cur)
            cur = by.get(cur.get("owner"))
        if cur:
            path.append(cur)
        chains.append(path)
    return rings, chains


def _wait_row(path: list[dict], ring: bool) -> str:
    """task → what it waits for → who holds that → … A ring closes with a line back to the start."""
    bw, bh, gap, y = 172, 62, 78, 6
    items = []
    for i, t in enumerate(path):
        items.append(("task", t["name"], f'priority {t["prio"]}, {t["state"]}'))
        if t.get("waits_text") and (ring or i < len(path) - 1 or not t.get("owner")):
            items.append(("thing", t["waits_text"], "held by" if t.get("owner") else "nobody has given it yet"))
    out, cls = [], "bad" if ring else "main"
    for i, (kind, a, b) in enumerate(items):
        x = 2 + i * (bw + gap)
        la = _wrap(a, bw - 20, most=2)
        lb = _wrap(b, bw - 20, lambda s: _width(s) * .86, most=1) if kind == "task" or len(la) < 2 and b != "held by" else []
        shape = f'<rect class="box" x="{x}" y="{y}" width="{bw}" height="{bh}" rx="{8 if kind == "task" else 31}"/>'
        lines = [f'<text x="{x + bw / 2}" text-anchor="middle" y="{y + (26 if len(la) + len(lb) > 1 else 36) + j * 19}"{" style=font-weight:600" if kind == "task" else ""}>{e(s)}</text>' for j, s in enumerate(la)]
        if kind == "task":
            lines.append(f'<text class="k" style="font-weight:400" x="{x + bw / 2}" text-anchor="middle" y="{y + 26 + 19 * len(la)}">{e(lb[0])}</text>')
        elif lb:
            lines.append(f'<text class="k" style="font-weight:400" x="{x + bw / 2}" text-anchor="middle" y="{y + 26 + 19 * len(la)}">{e(lb[0])}</text>')
        out.append(shape + "".join(lines))
        if i < len(items) - 1:
            word = "waits for" if kind == "task" else "held by"
            out.append(f'<path class="edge {cls}" d="M{x + bw} {y + bh / 2}h{gap - 7}"/><path class="tip {cls}" d="M{x + bw + gap - 8} {y + bh / 2 - 5}v10l8 -5z"/>'
                       f'<text class="k" style="font-weight:400" x="{x + bw + gap / 2 - 3}" y="{y + bh / 2 - 9}" text-anchor="middle">{word}</text>')
    w = 4 + len(items) * (bw + gap) - gap
    h = y + bh + 4
    if ring:
        x1, x0, yb = 2 + (len(items) - 1) * (bw + gap) + bw / 2, 2 + bw / 2, y + bh + 26
        out.append(f'<path class="edge bad" d="M{x1} {y + bh}V{yb}H{x0}V{y + bh + 8}"/><path class="tip bad" d="M{x0 - 5} {y + bh + 9}h10l-5 -8z"/>'
                   f'<text class="k" x="{(x0 + x1) / 2}" y="{yb + 16}" text-anchor="middle">held by {e(path[0]["name"])}, so nobody can continue</text>')
        h = yb + 24
    say = "; ".join(f'{t["name"]} waits for {t["waits_text"]}' for t in path if t.get("waits_text"))
    return f'<div class="scroll"><svg width="{w}" height="{h}" role="img" aria-label="{e(say)}">{"".join(out)}</svg></div>'


def tasks_view(entry: dict) -> str:
    tasks = entry.get("tasks") or []
    if not tasks:
        return ""
    rings, chains = _rings(tasks)
    out = [f'<h2>Which task waits for what</h2><p class="sub">Boxes are tasks, rounded shapes are what they wait for. Read left to right: a task waits for a thing, which is held by the next task. From {_ref(entry)}.</p>']
    for r in rings:
        out.append(f'<p>{_chip("cause", "Deadlock: each of these tasks waits for one that waits for it")}</p>' + _wait_row(r, True))
    for c in chains:
        out.append(_wait_row(c, False))
    if not rings and not chains:
        out.append("<p>No task waits for a lock or a queue.</p>")
    for t in [t for r in rings for t in r]:
        if t.get("code"):
            out.append(f'<p style="margin:14px 0 0"><b>{e(t["name"])}</b> is stuck at {e(t["code"]["file"])}:{t["code"]["line"]}</p>{_code(t["code"])}')
    low = tasks[0]["urgent_low"]
    out.append(f'<div class="scroll" style="margin-top:18px"><table><thead><tr><th>Task</th><th>Priority ({"lower" if low else "higher"} is more urgent)</th><th>State</th><th>Most stack ever used</th></tr></thead><tbody>')
    for t in sorted(tasks, key=lambda t: t["prio"] if low else -t["prio"]):
        stack = "not known"
        size, free = t.get("stack_size"), t.get("stack_min_free")
        if size and free is not None:
            tight = free < 64
            stack = (f'<span class="bar{" low" if tight else ""}"><i style="width:{min(100, 100 * (size - free) / size):.0f}%"></i></span>'
                     f'{size - free} of {size} bytes' + (f"<br>{_chip('cause', f'only {free} bytes left')}" if tight else ""))
        elif free is not None:
            stack = f"{free} bytes never used"
        out.append(f'<tr><td class="n">{e(t["name"])}</td><td>{t["prio"]}</td><td>{e(t["state"])}{", waiting for " + e(t["waits_text"]) if t.get("waits_text") else ""}</td><td>{stack}</td></tr>')
    return "".join(out) + "</tbody></table></div>"


def interrupts_view(entry: dict) -> str:
    d = entry.get("interrupts")
    if not d or not d["rows"]:
        return ""
    rows = [dict(r, kind="irq") for r in d["rows"]] + [dict(r, kind="system", state="system", handler="", problems=[]) for r in d["system"]]
    rows.sort(key=lambda r: (r["raw"], r["kind"] == "system"))
    ceil = d.get("ceiling")
    out = [f'<h2>Which interrupt can stop which</h2><p class="sub">Most urgent at the top: a row can interrupt every row with a larger number. From {_ref(entry)}.</p>'
           '<div class="scroll" style="margin-top:18px"><table><thead><tr><th>Priority</th><th>Interrupt</th><th>Handler</th><th>Problem</th></tr></thead><tbody>']
    line = f'<tr class="ceil"><td colspan="4">FreeRTOS limit: only interrupts below this line (priority {e(d.get("ceiling_level"))} or a larger number) may call FreeRTOS functions</td></tr>'
    drawn = not ceil
    for r in rows:
        if not drawn and r["raw"] >= ceil:
            out.append(line)
            drawn = True
        bad = "<br>".join(_chip("cause", "") + " " + e(p) for p in r["problems"])
        out.append(f'<tr><td>{e(r["level"])}</td><td class="n">{e(r["name"])}{"" if r["state"] in ("enabled", "system") else " (" + e(r["state"].lower()) + ")"}</td><td><code>{e(r["handler"])}</code></td><td>{bad}</td></tr>')
    if not drawn:
        out.append(line)
    return "".join(out) + "</tbody></table></div>"


def signals_view(m: Map) -> str:
    """Every cited recording once, with a numbered mark for each step that names a moment in it, and a closer look at each mark."""
    out, seen = [], {}
    fixed = {id(p) for p in m.fix_proof}
    for n, p in [(n.text, p) for n in m.nodes if n.kind != "ruled_out" for p in n.proof] + [("After the fix: " + m.fix, p) for p in m.fix_proof]:
        if p.signals:
            seen.setdefault(p.ref, []).append((n, p))
    if not seen:
        return ""
    out.append('<h2>The signals over time</h2><p class="sub">Point at a wave to read the values. Red marks are the moments that steps in the graph are about. '
               'Solid grey blocks are changes too close together to draw at this size.</p>')
    for ref, uses in seen.items():
        sig = uses[0][1].signals
        marks, notes = [], []
        for text, p in uses:
            if p.mark and p.mark["t0"] is not None and all(p.mark["t0"] != k["t0"] for _, k in marks):
                marks.append((str(len(marks) + 1), p.mark))
                notes.append(f"<b>{len(marks)}</b> {e(text)}")
        after = " after the fix" if all(id(p) in fixed for _, p in uses) else ""
        gap = f" Samples are up to {sig['gap'] * 1e3:.2g} ms apart, so shorter changes can be missing." if sig["gap"] else ""
        out.append(f'<p style="margin:18px 0 0"><b>{_ref(uses[0][1].entry)}</b>{after}: {e(sig["source"])}.{gap}</p>' + waves.full(sig, sig["t0"], sig["t1"], marks))
        out += [f"<p>{x}</p>" for x in notes]
        whole = sig["t1"] - sig["t0"]
        for num, k in marks:
            a, b = waves.window(sig, k)
            if b - a < whole * 0.4:
                out.append(f'<p class="sub" style="margin:14px 0 0">Closer look at {num}</p>' + waves.full(sig, a, b, [(num, k)], k["channels"] or None))
    return "".join(out)


def _raw(entry: dict, quotes: list[str]) -> str:
    """The whole answer, with the cited words marked. A quote may span lines, so match on any run of spaces."""
    text = entry["text"]
    spans = []
    for q in quotes:
        if m := re.search(r"\s+".join(re.escape(w) for w in squash(q).split(" ")), text):
            spans.append(m.span())
    out, at = [], 0
    for a, b in sorted(spans):
        if a >= at:
            out += [e(text[at:a]), "<mark>", e(text[a:b]), "</mark>"]
            at = b
    out.append(e(text[at:]))
    args = ", ".join(f"{k}={v}" for k, v in entry["args"].items())
    return (f'<details id="{e(entry["id"])}"><summary><b>{e(entry["id"])}</b> <code>{e(entry["tool"])}({e(args)})</code> <span class="sub">{e(entry["time"])}</span></summary>'
            f'<pre>{"".join(out)}</pre></details>')


def page(m: Map, board: str) -> str:
    kind = "open" if not m.causes else "symptom" if m.assumed else "cause"
    out = [_chip(kind, m.verdict), f"<h1>{e(m.title)}</h1>"]
    if m.assumed:
        out.append(f'<p class="sub">{len(m.assumed)} step{"s" if len(m.assumed) > 1 else ""} on the way to the cause {"were" if len(m.assumed) > 1 else "was"} assumed, not read. Look for the dashed boxes.</p>')
    if m.fix:
        ok = bool(m.fix_proof)
        out.append(f'<div class="fix{" ok" if ok else ""}">{_chip("fix" if ok else "open", "Fix, checked on the board" if ok else "Fix, not checked on the board yet")}<br>{e(m.fix)}</div>')
    out.append(f'<h2>From what went wrong to why</h2><p class="sub">{"Read down the thick line: each" if m.causes else "Read downwards: each"} step is explained by the one below it. Small text is copied from the board, the code or a manual. Click it to see the whole answer.</p>')
    out += [cause_graph(m), signals_view(m)]
    ents = m.entries
    for view, key in ((call_chain, "frames"), (tasks_view, "tasks"), (interrupts_view, "interrupts")):
        # The newest cited reading before the fix: later ones show the repaired board.
        # Readings that only rule something out would lead the eye away.
        used = {p.ref for n in m.nodes if n.kind != "ruled_out" for p in n.proof}
        have = [x for x in ents if x.get(key) and x["id"] in used]
        if have:
            out.append(view(have[-1]))
    drawn = "".join(out)
    codes = {p.ref: p for n in m.nodes for p in n.proof if p.code and f'id="{_anchor(p.ref)}"' not in drawn}
    if codes:
        out.append("<h2>The code that was cited</h2>")
        out += [f'<p style="margin:12px 0 0"><code>{e(p.ref)}</code></p>{_code(p.code)}' for p in codes.values()]
    if ents:
        out.append('<h2>Everything the steps are based on</h2><p class="sub">The full answers, with the cited words marked.</p>')
        quotes = [p for n in m.nodes for p in n.proof] + m.fix_proof
        out += [_raw(x, [p.quote for p in quotes if p.ref == x["id"]]) for x in ents]
    out.append(f'<footer>{e(board)}{" · " if board else ""}Made {time.strftime("%Y-%m-%d %H:%M")} by ProbeWise. This file may hold details of your firmware: look through it before you share it.</footer>')
    # Opening a closed section when a step links to it is the only script; the page reads fine without it.
    script = "addEventListener('hashchange',f);function f(){var d=location.hash&&document.getElementById(location.hash.slice(1));if(d&&d.tagName=='DETAILS'){d.open=true;d.scrollIntoView()}}f();" + waves.SCRIPT
    return (f'<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{e(m.title)}</title>'
            f'<style>{STYLE}</style></head><body><main>{"".join(out)}</main><script>{script}</script></body></html>')
