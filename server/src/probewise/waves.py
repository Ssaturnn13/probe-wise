"""Draws signals over time: a small strip inside a step of the graph, and a full view with a time axis."""
from __future__ import annotations

import bisect
import html
import json
import math
import textwrap

e = lambda s: html.escape(str(s), quote=True)


def _segments(c: dict, t0: float, t1: float, most: int) -> list[tuple[float, float, object, object]]:
    """(start, end, lowest, highest) pieces of a channel between t0 and t1. Where there is more than fits, neighbours are merged."""
    ts, vs = c["t"], c["v"]
    a, b = max(0, bisect.bisect_right(ts, t0) - 1), bisect.bisect_left(ts, t1)
    if c["kind"] == "analog":
        b = min(len(ts), b + 1)
    n = b - a
    if n <= most:
        return [(max(ts[i], t0) if c["kind"] != "analog" else ts[i], min(ts[i + 1], t1) if i + 1 < len(ts) else t1, vs[i], vs[i]) for i in range(a, b)]
    out, i, step = [], a, (t1 - t0) / most
    for k in range(most):
        end = t0 + (k + 1) * step
        j = max(i, bisect.bisect_left(ts, end, i, b))
        part = vs[i:j] or [vs[max(i - 1, a)]]
        if i > a and c["kind"] != "analog":
            part = part + [vs[i - 1]]  # the level it came in with
        if c["kind"] == "state":
            lo = hi = part[0] if len(set(part)) == 1 else "…"
        else:
            lo, hi = min(part), max(part)
        if out and out[-1][2:] == (lo, hi) and (lo == hi or c["kind"] == "digital"):
            out[-1] = (out[-1][0], end, lo, hi)
        else:
            out.append((t0 + k * step, end, lo, hi))
        i = j
    return out


def _lane(c: dict, t0: float, t1: float, x: float, w: float, y: float, h: float, most: int, scale=None) -> str:
    X = lambda t: round(x + (min(max(t, t0), t1) - t0) / (t1 - t0) * w, 2)
    seg = _segments(c, t0, t1, most)
    if not seg:
        return ""
    if c["kind"] == "state":
        out = []
        for a, b, v, _ in seg:
            xa, xb = X(a), X(b)
            wide = xb - xa
            out.append(f'<rect class="st{' off' if v in ('free', 'NULL') else ''}" x="{xa}" y="{y}" width="{max(wide - 1, .6):.2f}" height="{h}" rx="{min(3, wide / 3):.1f}"><title>{e(v)}</title></rect>')
            s = str(v)
            if wide > 7.4 * len(s) + 10:
                out.append(f'<text class="q" x="{(xa + xb) / 2:.1f}" y="{y + h / 2 + 4}" text-anchor="middle">{e(s)}</text>')
        return "".join(out)
    lo, hi = scale or (0, 1)
    Y = lambda v: round(y + h - (v - lo) / ((hi - lo) or 1) * h, 2)
    line, blocks, pen = [], [], False
    for a, b, l, u in seg:
        xa, xb = X(a), X(b)
        if l != u:  # more happens here than can be drawn: fill from lowest to highest
            blocks.append(f'<rect class="busy" x="{xa}" y="{Y(u)}" width="{max(xb - xa, .8):.2f}" height="{max(Y(l) - Y(u), 1):.2f}"/>')
            pen = False
        elif c["kind"] == "analog":
            line.append(f'{"L" if pen else "M"}{xa} {Y(l)}')
            pen = True
        else:
            line.append(f'{f"V{Y(l)}" if pen else f"M{xa} {Y(l)}"}H{xb}')
            pen = True
    return "".join(blocks) + (f'<path class="wave" d="{"".join(line)}"/>' if line else "")


def _scale(c: dict) -> tuple[float, float]:
    if c["kind"] in ("digital", "state"):
        return 0, 1
    lo, hi = min(c["v"]), max(c["v"])
    return (lo, hi) if lo != hi else (lo - 1, hi + 1)


def window(sig: dict, mark: dict | None) -> tuple[float, float]:
    """What to show around a moment: the event with some room, or a fair part of the recording when it has no length."""
    a, b = sig["t0"], sig["t1"]
    if not mark or mark["t0"] is None:
        return a, b
    if mark.get("t1") and mark["t1"] > mark["t0"]:
        room = (mark["t1"] - mark["t0"]) * 0.25
        return max(a, mark["t0"] - room), min(b, mark["t1"] + room)
    # A moment: show enough before it to see what was normal, ten or so changes of the channel it is about.
    near = 0.0
    for c in sig["channels"]:
        if c["name"] in mark["channels"]:
            i = bisect.bisect_right(c["t"], mark["t0"])
            near = max(near, mark["t0"] - c["t"][max(0, i - 8)])
    near = near or (b - a) * 0.1
    return max(a, mark["t0"] - near), min(b, mark["t0"] + near)


def strip(sig: dict, mark: dict | None, x: float, y: float, w: float) -> tuple[float, str]:
    """A few lanes without an axis, small enough for a box in the graph. Returns its height and drawing."""
    names = (mark or {}).get("channels") or [c["name"] for c in sig["channels"]]
    chans = [c for c in sig["channels"] if c["name"] in names][:3]
    t0, t1 = window(sig, mark)
    out, top, h = [], y, 20
    for c in chans:
        out.append(f'<text class="k" style="font-weight:400" x="{x}" y="{top + 10}">{e(c["name"][:40])}</text>')
        out.append(_lane(c, t0, t1, x, w, top + 16, h, 130, _scale(c)))
        top += 16 + h + 8
    if mark and mark["t0"] is not None:
        out.insert(0 if mark.get("t1") else len(out), _band(mark, t0, t1, x, w, y + 13, top - y - 16))
    out.append(f'<text class="k" style="font-weight:400" x="{x}" y="{top + 8}">{e(_t(t0))}</text><text class="k" style="font-weight:400" x="{x + w}" y="{top + 8}" text-anchor="end">{e(_t(t1))}</text>')
    return top + 14 - y, "".join(out)


def _band(mark: dict, t0: float, t1: float, x: float, w: float, y: float, h: float, label: str = "") -> str:
    X = lambda t: x + (min(max(t, t0), t1) - t0) / (t1 - t0) * w
    a, b = X(mark["t0"]), X(mark.get("t1") or mark["t0"])
    out = f'<rect class="band{" now" if b - a < 2 else ""}" x="{a:.1f}" y="{y}" width="{max(b - a, 2):.1f}" height="{h}"/>'
    if label:
        out += f'<circle cx="{a:.1f}" cy="{y - 9}" r="9" style="fill:var(--red)"/><text x="{a:.1f}" y="{y - 4.5}" text-anchor="middle" style="fill:#fff;font-size:12px;font-weight:700">{label}</text>'
    return out


def _t(t: float, step: float | None = None) -> str:
    if not t:
        return "0"
    size = max(abs(t), step or 0)
    for unit, k in (("s", 1), ("ms", 1e3), ("µs", 1e6)):
        if size * k >= 1 or unit == "µs":
            digits = max(0, -math.floor(math.log10(step * k) + 1e-9)) if step else 2
            s = f"{t * k:.{digits}f}"
            return f"{s if step else s.rstrip('0').rstrip('.')} {unit}"
    return ""


def _ticks(t0: float, t1: float) -> tuple[list[float], float]:
    raw = (t1 - t0) / 6
    p = 10 ** math.floor(math.log10(raw))
    step = next(m * p for m in (1, 2, 5, 10) if m * p >= raw)
    first = math.ceil(t0 / step - 1e-9)
    return [k * step for k in range(first, int(t1 / step + 1e-9) + 1)], step


def full(sig: dict, t0: float, t1: float, marks: list[tuple[str, dict]], names: list[str] | None = None) -> str:
    """All lanes on one time axis, with numbered marks. Pointing at it shows the time and every value."""
    chans = [c for c in sig["channels"] if not names or c["name"] in names]
    left, w, y0 = 150, 870, 26
    out, y, info = [], y0, []
    for c in chans:
        h = 24 if c["kind"] in ("digital", "state") else 56
        sc = _scale(c)
        name = textwrap.wrap(c["name"], 17)[:2]
        out += [f'<text x="0" y="{y + h / 2 + 5 - 8 * (len(name) - 1) + 16 * i}"{" style=font-size:13px" if len(name) > 1 else ""}>{e(s)}</text>' for i, s in enumerate(name)]
        if c["kind"] in ("steps", "analog"):
            out += [f'<text class="k" style="font-weight:400" x="{left - 8}" y="{yy}" text-anchor="end">{sc[k]:.4g}</text>' for k, yy in ((1, y + 5), (0, y + h + 4))]
        out.append(_lane(c, t0, t1, left, w, y, h, 1200 if c["kind"] != "state" else 400, sc))
        ts = _segments(c, t0, t1, 1200)
        info.append([c["name"], [round(s[0], 9) for s in ts], [s[2] if s[2] == s[3] else f"{s[2]} … {s[3]}" for s in ts]])
        y += h + 18
    bottom = y - 6
    grid = []
    ticks, step = _ticks(t0, t1)
    for t in ticks:
        x = left + (t - t0) / (t1 - t0) * w
        grid.append(f'<path class="grid" d="M{x:.1f} {y0 - 4}V{bottom}"/><text class="k" style="font-weight:400" x="{x:.1f}" y="{bottom + 16}" text-anchor="{"end" if x > left + w - 24 else "middle"}">{e(_t_axis(t, t1, step))}</text>')
    shown = [(n, m) for n, m in marks if m["t0"] is not None and t0 <= m["t0"] <= t1]
    bands = [_band(m, t0, t1, left, w, y0 - 6, bottom - y0 + 6, n) for n, m in shown]
    data = e(json.dumps({"t0": t0, "t1": t1, "x": left, "w": w, "c": info}, ensure_ascii=False))
    return (f'<div class="scroll waves" data-w="{data}"><svg width="{left + w + 6}" height="{bottom + 24}" aria-label="Signals over time: {e(", ".join(c["name"] for c in chans))}">'
            + "".join(grid + [b for b, (_, m) in zip(bands, shown) if m.get("t1")] + out + [b for b, (_, m) in zip(bands, shown) if not m.get("t1")]) + f'<path class="cur" d="M0 {y0 - 6}V{bottom}" visibility="hidden"/></svg></div><p class="read mono sub">&nbsp;</p>')


def _t_axis(t: float, t1: float, step: float) -> str:
    """One unit for the whole axis, picked by its far end."""
    unit, k = next((u, k) for u, k in (("s", 1), ("ms", 1e3), ("µs", 1e6), ("ns", 1e9)) if step * k >= 0.1 or u == "ns")
    digits = max(0, -math.floor(math.log10(step * k) + 1e-9))
    return f"{t * k:.{digits}f} {unit}"


SCRIPT = """document.querySelectorAll('.waves').forEach(function(d){var w=JSON.parse(d.dataset.w),s=d.querySelector('svg'),c=s.querySelector('.cur'),r=d.nextElementSibling;
s.addEventListener('pointermove',function(ev){var x=ev.clientX-s.getBoundingClientRect().left;x=Math.max(w.x,Math.min(w.x+w.w,x));var t=w.t0+(x-w.x)/w.w*(w.t1-w.t0);
c.setAttribute('visibility','visible');c.setAttribute('transform','translate('+x+' 0)');
r.textContent=(t*1e3).toFixed(4)+' ms   '+w.c.map(function(k){var a=0,b=k[1].length;while(a<b){var m=(a+b)>>1;if(k[1][m]<=t)a=m+1;else b=m}return k[0]+' = '+k[2][Math.max(0,a-1)]}).join('   ')});
s.addEventListener('pointerleave',function(){c.setAttribute('visibility','hidden');r.textContent='\\u00a0'})});"""
STYLE = """.wave{fill:none;stroke:var(--ink);stroke-width:1.75;stroke-linejoin:round}.busy{fill:var(--ink2)}.st{fill:var(--line)}.grid{stroke:var(--line);stroke-width:1;fill:none}.band{fill:var(--red);fill-opacity:.22}.band.now{fill-opacity:.85}.st.off{fill:none;stroke:var(--line)}.cur{stroke:var(--ink2);stroke-width:1;fill:none}.waves{margin-top:14px}.waves svg{touch-action:pan-x}.read{min-height:1.5em;margin:2px 0 8px;max-width:none;white-space:pre-wrap}
"""
