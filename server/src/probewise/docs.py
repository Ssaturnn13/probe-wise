"""Local index of chip and board PDFs.

Manuals run to thousands of pages, so nothing here returns a whole document. The
index stores each page's text with its chapter path, and a table of register
definitions, so that an answer always comes back with a document and page number.
"""
from __future__ import annotations

import hashlib
import io
import re
import sqlite3
from pathlib import Path

import pypdfium2 as pdfium

KINDS = ("reference", "datasheet", "programming", "errata", "user", "schematic", "appnote", "other")
SCHEMA = """
CREATE TABLE IF NOT EXISTS docs(id INTEGER PRIMARY KEY, name TEXT UNIQUE, path TEXT, sha TEXT, kind TEXT,
    title TEXT, revision TEXT, pages INTEGER, textless INTEGER);
CREATE TABLE IF NOT EXISTS toc(doc INTEGER, level INTEGER, title TEXT, page INTEGER);
CREATE TABLE IF NOT EXISTS regs(doc INTEGER, name TEXT, page INTEGER, section TEXT, title TEXT);
CREATE VIRTUAL TABLE IF NOT EXISTS pages USING fts5(section, body, doc UNINDEXED, page UNINDEXED, toclike UNINDEXED,
    tokenize="unicode61 tokenchars '_'");
"""
# "6.3.3 RCC clock configuration register (RCC_CFGR)" - the name in brackets is what we index.
REG_HEADING = re.compile(r"\(([A-Z][A-Za-z0-9]*_[A-Za-z0-9_]+)(?:, ?x ?=[^)]*)?\)(?:\s*\(.{0,90}?\))?\s*$", re.M)
# Arm core registers have no peripheral prefix: "(CFSR; UFSR+BFSR+MMFSR)", "(AIRCR)".
CORE_HEADING = re.compile(r"^\d+(?:\.\d+)+ .*\(([A-Z][A-Z0-9_]{2,})(?:;[^)]*)?\)\s*$", re.M)
# Espressif: "Register 5.1. GPIO_OUT_REG (0x0004)", "Register 1.5. mstatus (0x300)". _REG is not part of the name in the SVD files.
ESP_HEADING = re.compile(r"^Register \d+\.\d+\.? +([A-Za-z]\w*?)(?:_REG)? *\((?:[^\n]*\()?[^\n]*0x[0-9A-Fa-f]+[^\n]*\) *$", re.M)
STOP = set("a an and are as at be by can do does for from how in into is it of on or that the this to what when where which why with should i my".split())


def connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, check_same_thread=False)
    db.executescript(SCHEMA)
    return db


def guess_kind(filename: str, first_pages: str) -> str:
    n, t = filename.lower(), first_pages[:3000].lower()
    for pat, kind in ((r"(^|[^a-z])rm\d{4}", "reference"), (r"(^|[^a-z])pm\d{4}", "programming"),
                      (r"(^|[^a-z])es\d{4}|errata", "errata"), (r"(^|[^a-z])um\d{4}", "user"),
                      (r"(^|[^a-z])an\d{4}", "appnote"), (r"schematic|(^|[^a-z])mb\d{4}|(^|[^a-z])sch([^a-z]|$)", "schematic")):
        if re.search(pat, n):
            return kind
    for word, kind in (("errata", "errata"), ("reference manual", "reference"), ("programming manual", "programming"),
                       ("application note", "appnote"), ("user manual", "user"), ("schematic", "schematic"), ("datasheet", "datasheet"),
                       ("data sheet", "datasheet"), ("production data", "datasheet")):
        if word in t:
            return kind
    return "datasheet" if n.startswith("ds") else "other"


def _strip_repeats(texts: list[str]) -> list[str]:
    """Drop running headers and footers: short lines that recur, apart from digits, near page edges."""
    from collections import Counter
    norm = lambda s: re.sub(r"\d+", "#", s.strip())
    c: Counter = Counter()
    split = [t.replace("\r\n", "\n").replace("\r", "\n").split("\n") for t in texts]
    for ls in split:
        c.update({norm(x) for x in ls[:4] + ls[-4:] if x.strip()})
    limit = 6
    # Bit-number rows and "rw rw rw" rows recur too, and those are content.
    runner = lambda s: re.search(r"[A-Za-z]{4}", s) and not re.match(r"\s*(Bits?\b|Reserved|Note)", s)
    out = []
    for ls in split:
        n = len(ls)
        out.append("\n".join(x for i, x in enumerate(ls)
                             if not ((i < 4 or i >= n - 4) and runner(x) and len(x) < 160 and c[norm(x)] > limit)).strip())
    return out


def ingest(db: sqlite3.Connection, pdf: Path, kind: str | None = None, name: str | None = None) -> dict:
    if not pdf.exists():
        raise FileNotFoundError(f"No such file: {pdf}")
    if kind and kind not in KINDS:
        raise ValueError(f"kind must be one of {KINDS}")
    sha = hashlib.sha256(pdf.read_bytes()).hexdigest()
    row = db.execute("SELECT name FROM docs WHERE sha=?", (sha,)).fetchone()
    if row:
        if kind:
            db.execute("UPDATE docs SET kind=? WHERE sha=?", (kind, sha))
        db.execute("UPDATE docs SET path=? WHERE sha=?", (str(pdf), sha))
        db.commit()
        return {**describe(db, row[0]), "note": "already indexed"}
    doc = pdfium.PdfDocument(str(pdf))
    try:
        raw = []
        for i in range(len(doc)):
            page = doc[i]
            tp = page.get_textpage()
            raw.append(tp.get_text_range().replace("\ufffe", "-"))  # pdfium's mark for a hyphen at a line end
            tp.close()
            page.close()
        toc = []
        for b in doc.get_toc():
            dest = b.get_dest()
            idx = dest.get_index() if dest else None
            if idx is not None:
                toc.append((b.level, re.sub(r"\s+", " ", b.get_title()).strip(), idx + 1))
        title = (doc.get_metadata_dict().get("Title") or "").strip()
    finally:
        doc.close()
    head = "\n".join(raw[:2])
    kind = kind or guess_kind(pdf.name, head)
    rev = re.search(r"\b(?:Rev(?:ision)?\.?\s*)(\d+(?:\.\d+)?)", "\n".join(raw[:3]))
    textless = sum(1 for t in raw if len(t.strip()) < 20)
    texts = _strip_repeats(raw)
    name = name or re.sub(r"\s+", "_", pdf.stem)
    db.execute("BEGIN")
    try:
        old = db.execute("SELECT id FROM docs WHERE name=?", (name,)).fetchone()
        if old:
            _drop(db, old[0])
        did = db.execute("INSERT INTO docs(name,path,sha,kind,title,revision,pages,textless) VALUES(?,?,?,?,?,?,?,?)",
                         (name, str(pdf), sha, kind, title, rev[1] if rev else "", len(raw), textless)).lastrowid
        db.executemany("INSERT INTO toc VALUES(?,?,?,?)", [(did, *t) for t in toc])
        # Walk the outline alongside the pages so each page knows its chapter path.
        path: list[tuple[int, str]] = []
        k = 0
        for i, body in enumerate(texts, 1):
            carried = " > ".join(t for _, t in path)
            started = []
            while k < len(toc) and toc[k][2] <= i:
                lvl, t, _ = toc[k]
                path = [(l, x) for l, x in path if l < lvl] + [(lvl, t)]
                started.append(" > ".join(x for _, x in path))
                k += 1
            section = " | ".join(([carried] if carried else []) + started[-6:]) if started else carried
            toclike = int(len(re.findall(r"\.{6,}|(?:\. ){6,}", body)) > 8)
            db.execute("INSERT INTO pages(section,body,doc,page,toclike) VALUES(?,?,?,?,?)", (section, body, did, i, toclike))
            if toclike:
                continue
            found = list(REG_HEADING.finditer(body))
            if kind == "programming":
                found += [m for m in CORE_HEADING.finditer(body) if m[1] not in {f[1] for f in found}]
            for m in ESP_HEADING.finditer(body):
                db.execute("INSERT INTO regs VALUES(?,?,?,?,?)", (did, m[1], i, section, m[0].strip()))
            for m in found:
                after = body[m.end():m.end() + 500]
                if re.search(r"Address( offset)?\s*:|Reset value\s*:|Offset address", after, re.I):
                    line = body[body.rfind("\n", 0, m.start()) + 1:m.end()].strip()
                    # The chapter it belongs to: the last heading that starts above it on this page, else the one carried over.
                    above = [s for s in started if body.find(s.split(" > ")[-1][:30]) < m.start()]
                    here = next((s for s in reversed(started) if m[1] in s), None) or (above[-1] if above else carried) or section
                    db.execute("INSERT INTO regs VALUES(?,?,?,?,?)", (did, m[1], i, here, line))
        db.commit()
    except BaseException:
        db.rollback()
        raise
    return describe(db, name)


def _drop(db, did: int) -> None:
    db.execute("DELETE FROM pages WHERE doc=?", (did,))
    for t in ("toc", "regs"):
        db.execute(f"DELETE FROM {t} WHERE doc=?", (did,))
    db.execute("DELETE FROM docs WHERE id=?", (did,))


def remove(db, name: str) -> None:
    did = _doc(db, name)["id"]
    _drop(db, did)
    db.commit()


def describe(db, name: str) -> dict:
    d = _doc(db, name)
    d["registers_indexed"] = db.execute("SELECT count(*) FROM regs WHERE doc=?", (d["id"],)).fetchone()[0]
    d["outline_entries"] = db.execute("SELECT count(*) FROM toc WHERE doc=?", (d["id"],)).fetchone()[0]
    return d


def listing(db) -> list[dict]:
    return [describe(db, r[0]) for r in db.execute("SELECT name FROM docs ORDER BY kind,name").fetchall()]


def _doc(db, name: str) -> dict:
    cols = "id,name,path,kind,title,revision,pages,textless"
    row = db.execute(f"SELECT {cols} FROM docs WHERE name=?", (name,)).fetchone()
    if not row:
        rows = db.execute(f"SELECT {cols} FROM docs WHERE lower(name) LIKE ?", (f"%{name.lower()}%",)).fetchall()
        if len(rows) != 1:
            have = [r[0] for r in db.execute("SELECT name FROM docs").fetchall()]
            raise KeyError(f"{'Several documents match' if rows else 'No indexed document matches'} '{name}'. Indexed: {have}")
        row = rows[0]
    return dict(zip(cols.split(","), row))


# ---- which parts does a chapter apply to -------------------------------------------------

def _part_patterns(text: str) -> list[str]:
    """Part numbers named in a chapter title, with ST's shorthand '/07xx' expanded."""
    out = []
    for m in re.finditer(r"STM32[A-Z0-9x]+(?:/[0-9x][0-9A-Za-z]*)*", text):
        first, *rest = m[0].split("/")
        out.append(first)
        prefix = re.match(r"STM32[A-Z]+\d", first)
        for r in rest:
            if prefix:
                out.append(prefix[0] + r)
    return out


def applies_to(section: str, chip: str | None) -> bool | None:
    """True or False if the chapter names parts and the chip does or doesn't match, else None."""
    parts = _part_patterns(section)
    if not chip or not parts:
        return None
    chip = chip.upper()
    for p in parts:
        core = p.rstrip("x").upper() if p.endswith("x") else p.upper()
        if re.match("".join("." if c == "X" and i > 5 else re.escape(c) for i, c in enumerate(core)), chip):
            return True
    return False


def _instances(text: str, stem: str) -> set[int]:
    """Peripheral numbers a chapter title covers: 'TIM2 to TIM5' gives 2, 3, 4, 5."""
    s = re.escape(stem)
    out = {int(x) for x in re.findall(rf"\b{s}(\d+)", text)}
    for a, b in re.findall(rf"\b{s}(\d+)\s*(?:to|-|–)\s*(?:{s})?(\d+)", text):
        out.update(range(int(a), int(b) + 1))
    for lead, rest in re.findall(rf"\b{s}(\d+)((?:\s*[/,&]\s*\d+)+)", text):
        out.update(int(x) for x in re.findall(r"\d+", rest))
    return out


# ---- lookups -----------------------------------------------------------------------------

def _reg_regex(name: str) -> re.Pattern:
    """Manual names use x, y and n as placeholders: GPIOx_MODER, DMA_SxCR, GPIO_PINn."""
    out = ""
    holes = "" if name.islower() else "xyn"  # RISC-V's own registers are lower case and have no placeholders
    for ch in name:
        out += r"(?:\d+|[A-K])" if ch in holes else re.escape(ch)
    return re.compile(out, re.I)


def find_register(db, query: str, chip: str | None = None, limit: int = 6) -> list[dict]:
    q = query.strip().replace("->", "_").replace(".", "_").upper().removesuffix("_REG")
    per, _, reg = q.partition("_")
    stem = re.sub(r"\d+$", "", per)
    num = per[len(stem):]
    # GPIOA -> GPIO as well: the instance may be a letter.
    lettered = per[:-1] if re.fullmatch(r"GPIO[A-K]", per) else None
    wanted = {q, f"{stem}_{reg}"} | ({f"{lettered}_{reg}"} if lettered else set())
    if reg:  # SCB.CFSR is headed just "(CFSR; ...)" in the core manual
        wanted.add(reg)
    if per.startswith("UART") or per.startswith("LPUART"):
        wanted |= {f"USART{num}_{reg}", f"USART_{reg}"}
    out = []
    for did, name, page, section, title, dname, dkind in db.execute(
            "SELECT r.doc,r.name,r.page,r.section,r.title,d.name,d.kind FROM regs r JOIN docs d ON d.id=r.doc"):
        rx = _reg_regex(name)
        if "_" not in name and dkind != "programming" and not name.islower():
            continue
        hit = next((w for w in sorted(wanted, key=lambda w: w != q) if rx.fullmatch(w)), None)
        if not hit:
            continue
        ok = applies_to(section + " " + title, chip)
        score = 10 if ok else -10 if ok is False else 0
        inst = _instances(section, stem) if num else set()
        if inst:
            score += 5 if int(num) in inst else -8
        out.append({"doc": dname, "page": page, "name": name, "title": title, "section": section,
                    "applies_to_chip": ok, "covers_instance": (int(num) in inst) if inst else None, "score": score})
    out.sort(key=lambda r: (-r["score"], r["doc"], r["page"]))
    return out[:limit]


def search(db, query: str, doc: str | None = None, kind: str | None = None, chip: str | None = None, limit: int = 6) -> list[dict]:
    terms = [t for t in re.findall(r"[A-Za-z0-9_]+", query) if t.lower() not in STOP]
    if not terms:
        raise ValueError("The query has no searchable words.")
    alts, names_only = [], []  # names_only: PA2, USART2_TX, 0x40... the words that must match
    for t in terms:
        a = {t}
        m = re.fullmatch(r"([A-Z]+?)(\d+|[A-K])_(\w+)", t)
        if m:  # TIM2_CR1 is written TIMx_CR1 in the manual, USART2_BRR is USART_BRR.
            a |= {f"{m[1]}x_{m[3]}", f"{m[1]}_{m[3]}"}
        if re.fullmatch(r"[a-z]{4,}s", t):
            a.add(t[:-1])
        elif re.fullmatch(r"[a-z]{4,}", t):
            a.add(t + "s")
        alts.append("(" + " OR ".join(f'"{x}"' for x in sorted(a)) + ")")
        if re.search(r"[A-Z]\w*[\d_]|\d\w*[A-Z]", t):
            names_only.append(alts[-1])
    where, args = ["pages MATCH ?"], []
    if doc:
        where.append("doc=?")
        args.append(_doc(db, doc)["id"])
    if kind:
        where.append("doc IN (SELECT id FROM docs WHERE kind=?)")
        args.append(kind)
    sql = (f"SELECT rowid,doc,page,section,toclike,bm25(pages,6.0,1.0) FROM pages WHERE {' AND '.join(where)} "
           "ORDER BY bm25(pages,6.0,1.0) LIMIT 60")
    found: dict[int, tuple] = {}
    anyof = " OR ".join(alts)
    stages = [(" AND ".join(alts), 0.0), (anyof, 24.0)]
    if names_only and len(names_only) < len(alts):
        stages.insert(1, (f"{' AND '.join(names_only)} AND ({anyof})", 6.0))
    for expr, penalty in stages:
        if len(found) >= limit:
            break
        for r in db.execute(sql, [expr] + args):
            found.setdefault(r[0], (*r, r[5] + penalty))
    names = dict(db.execute("SELECT id,name FROM docs"))
    res = []
    for rowid, did, page, section, toclike, _, score in found.values():
        ok = applies_to(section, chip)
        res.append((score + (50 if toclike else 0) + (8 if ok is False else 0), did, page, section, ok, rowid))
    res.sort()
    out = []
    for score, did, page, section, ok, rowid in res[:limit]:
        body = db.execute("SELECT body FROM pages WHERE rowid=?", (rowid,)).fetchone()[0]
        out.append({"doc": names[did], "page": page, "section": section, "applies_to_chip": ok, "snippet": _snippet(body, terms)})
    return out


def _snippet(body: str, terms: list[str], width: int = 420) -> str:
    """The window of the page that holds the most distinct query words."""
    low = body.lower()
    hits = sorted((m.start(), t.lower()) for t in terms for m in re.finditer(re.escape(t.lower()), low))
    if not hits:
        return body[:width].strip()
    best = max(hits, key=lambda h: (len({t for p, t in hits if h[0] <= p < h[0] + width - 60}), -h[0]))
    start = max(0, best[0] - 60)
    return ("…" if start else "") + body[start:start + width].strip() + "…"


def outline(db, doc: str, match: str | None = None, max_level: int = 1, limit: int = 80) -> list[tuple[int, str, int]]:
    d = _doc(db, doc)
    rows = db.execute("SELECT level,title,page FROM toc WHERE doc=? ORDER BY rowid", (d["id"],)).fetchall()
    if match:
        rows = [r for r in rows if match.lower() in r[1].lower()]
    else:
        rows = [r for r in rows if r[0] <= max_level]
    return rows[:limit]


def _open_page(db, doc: str, page: int):
    d = _doc(db, doc)
    if not 1 <= page <= d["pages"]:
        raise ValueError(f"{d['name']} has pages 1 to {d['pages']}")
    p = Path(d["path"])
    if not p.exists():
        raise FileNotFoundError(f"The PDF has moved from {p}. Run docs_add with its new path.")
    pdf = pdfium.PdfDocument(str(p))
    return d, pdf, pdf[page - 1]


def read(db, doc: str, first: int, last: int) -> list[tuple[int, str, str]]:
    d = _doc(db, doc)
    if not 1 <= first <= last <= d["pages"]:
        raise ValueError(f"{d['name']} has pages 1 to {d['pages']}")
    return db.execute("SELECT page,section,body FROM pages WHERE doc=? AND page BETWEEN ? AND ? ORDER BY page",
                      (d["id"], first, last)).fetchall()


def _viewer(pg):
    """Map PDF coordinates to (x, y) as seen on screen, in points from the top left.

    Text positions ignore both the page's /Rotate flag and its box origin, and
    landscape tables and schematics use both.
    """
    rot = pg.get_rotation() % 360
    w, h = pg.get_size() if rot in (0, 180) else pg.get_size()[::-1]
    l, b, r, t = pg.get_cropbox()
    if abs(r - l - w) > 1 or abs(t - b - h) > 1:  # the box is inherited from a parent node, which pdfium's getter misses
        l, t = 0, h

    def at(px: float, py: float) -> tuple[float, float]:
        u, v = px - l, t - py
        return {0: (u, v), 90: (h - v, u), 180: (w - u, h - v), 270: (v, w - u)}[rot]
    return at


def _screen_box(at, box):
    (x1, y1), (x2, y2) = at(box[0], box[1]), at(box[2], box[3])
    return min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2)


def read_layout(db, doc: str, page: int) -> str:
    """Page text with columns kept in place, for tables that plain extraction scrambles."""
    _, pdf, pg = _open_page(db, doc, page)
    try:
        tp = pg.get_textpage()
        at = _viewer(pg)
        text = tp.get_text_range()
        chars = []
        for i, ch in enumerate(text):
            if ch.isspace() or not ch.isprintable():
                continue
            try:
                box = tp.get_charbox(i, loose=True)
            except Exception:
                continue
            chars.append((*_screen_box(at, box), ch))
        if not chars:
            return ""
        # Tables printed sideways without a /Rotate flag: successive letters step
        # along y instead of x, so turn the page upright.
        dx = sum(abs(b[0] - a[0]) < abs(b[1] - a[1]) for a, b in zip(chars, chars[1:]))
        if dx > len(chars) / 2:
            bottom = max(c[3] for c in chars)
            chars = [(bottom - y2, x1, bottom - y1, x2, ch) for x1, y1, x2, y2, ch in chars]
        # Drop letters that still run vertically: margin titles, not table content.
        def vertical(a, b):
            h = max(a[3] - a[1], 1)
            return abs((a[0] + a[2]) - (b[0] + b[2])) / 2 < 0.3 * h and 0.2 * h < abs(a[1] - b[1]) < 1.2 * h
        off = [False] * len(chars)
        for i in range(1, len(chars) - 1):
            if vertical(chars[i - 1], chars[i]) and vertical(chars[i], chars[i + 1]):
                off[i - 1] = off[i] = off[i + 1] = True
        chars = [c for c, o in zip(chars, off) if not o]
        if not chars:
            return ""
        widths = sorted(c[2] - c[0] for c in chars)
        cw = max(2.0, widths[len(widths) // 2])
        chars.sort(key=lambda c: (c[1] + c[3]) / 2)
        rows: list[list] = []
        for c in chars:
            mid = (c[1] + c[3]) / 2
            if rows and mid - rows[-1][0] < max(1.5, (c[3] - c[1]) * 0.35):
                rows[-1][1].append(c)
            else:
                rows.append([mid, [c]])
        x0 = min(c[0] for c in chars)
        out = []
        for _, row in rows:
            line, end = "", None
            for x1, _, x2, _, ch in sorted(row):
                if end is None or x1 - end > cw * 0.35:
                    line += " " * max(1 if line else 0, int((x1 - x0) / cw) - len(line))
                line += ch
                end = x2
            out.append(line.rstrip())
        indent = min((len(x) - len(x.lstrip()) for x in out if x), default=0)
        out = [x[indent:] for x in out]
        return "\n".join(out)
    finally:
        pdf.close()


def render(db, doc: str, page: int, region: tuple[float, float, float, float] | None = None, max_px: int = 1500) -> bytes:
    """PNG of a page, or of a region given as fractions (left, top, right, bottom) of the page."""
    _, pdf, pg = _open_page(db, doc, page)
    try:
        w, h = pg.get_size()
        l, t, r, b = region or (0, 0, 1, 1)
        if not (0 <= l < r <= 1 and 0 <= t < b <= 1):
            raise ValueError("region is left, top, right, bottom as fractions from 0 to 1")
        scale = min(max_px / max((r - l) * w, (b - t) * h), 12)
        img = pg.render(scale=scale, crop=(l * w, (1 - b) * h, (1 - r) * w, t * h)).to_pil()
        buf = io.BytesIO()
        img.convert("RGB").save(buf, "PNG")
        return buf.getvalue()
    finally:
        pdf.close()


def locate(db, doc: str, text: str, limit: int = 40) -> list[dict]:
    """Where a label such as 'PB12' or 'U3' appears, as page and position fractions."""
    d = _doc(db, doc)
    rows = db.execute("SELECT page,body FROM pages WHERE doc=? ORDER BY page", (d["id"],)).fetchall()
    rx = re.compile(rf"(?<![A-Za-z0-9]){re.escape(text)}(?![A-Za-z0-9])", re.I)
    pages = [p for p, b in rows if rx.search(b)]
    out: list[dict] = []
    if not pages:
        return out
    pdf = pdfium.PdfDocument(d["path"])
    try:
        for p in pages:
            pg = pdf[p - 1]
            w, h = pg.get_size()
            at = _viewer(pg)
            tp = pg.get_textpage()
            full = tp.get_text_range()
            for m in rx.finditer(full):
                boxes = []
                for i in range(m.start(), m.end()):
                    try:
                        boxes.append(tp.get_charbox(i))
                    except Exception:
                        pass
                if not boxes:
                    continue
                x1, y1, x2, y2 = _screen_box(at, (min(b[0] for b in boxes), min(b[1] for b in boxes),
                                                  max(b[2] for b in boxes), max(b[3] for b in boxes)))
                x, y = (x1 + x2) / 2 / w, (y1 + y2) / 2 / h
                out.append({"page": p, "x": round(x, 3), "y": round(y, 3),
                            "context": re.sub(r"\s+", " ", full[max(0, m.start() - 30):m.end() + 40]).strip()})
                if len(out) >= limit:
                    return out
    finally:
        pdf.close()
    return out
