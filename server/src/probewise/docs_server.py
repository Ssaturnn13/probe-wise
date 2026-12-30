"""MCP server for the paper side of the job: manuals, schematics, netlists, register maps."""
from __future__ import annotations

import functools
import inspect
import threading

from mcp.server.mcpserver import Image, MCPServer
from mcp.types import ToolAnnotations

from . import docs, evidence, netlist, profile, svd

server = MCPServer("probewise-docs", instructions=(
    "Search the project's own chip manuals, datasheets, errata, board manuals and schematics. Every result carries a document and "
    "page: cite them. If nothing is indexed, index the PDFs with docs_add before answering from memory."))
_lock = threading.RLock()
_db = None
_db_path = None
READ = ToolAnnotations(read_only_hint=True, open_world_hint=False)
LOCAL = ToolAnnotations(read_only_hint=False, destructive_hint=False, open_world_hint=False)


def db():
    global _db, _db_path
    p = profile.bench_dir(create=True) / "docs.sqlite"
    if _db is None or _db_path != p:
        _db, _db_path = docs.connect(p), p
    return _db


def tool(annotations=READ, record=False):
    """Serialise calls and turn expected errors into plain text the agent can act on."""
    def deco(fn):
        @functools.wraps(fn)
        def run(*a, **k):
            with _lock:
                try:
                    return fn(*a, **k)
                except (KeyError, ValueError, FileNotFoundError) as e:
                    return f"Error: {e.args[0] if e.args else e}"

        @functools.wraps(fn)
        def recorded(*a, **k):
            with _lock:
                evidence.begin()
                out = run(*a, **k)
                if not isinstance(out, str) or out.startswith("Error:"):
                    return out
                return f"{out}\n[{evidence.add('D', fn.__name__, dict(inspect.signature(fn).bind(*a, **k).arguments), out)}]"
        run.recorded = recorded if record else run
        server.tool(annotations=annotations, structured_output=False)(run.recorded)
        return run
    return deco


def _chip() -> str | None:
    return profile.load().get("chip")


def _short(section: str) -> str:
    """Chapter path without the repetition: the chapter, then what starts on this page."""
    parts = section.split(" | ")
    if len(parts) == 1:
        return section
    chapter = parts[-1].split(" > ")[0]
    return f"{chapter} > … > " + " | ".join(p.split(" > ")[-1] for p in parts[-4:])


def _flag(r: dict) -> str:
    out = ""
    if r.get("applies_to_chip") is False:
        out += f"  [WRONG PART: this chapter is for other parts, not {_chip()}]"
    if r.get("covers_instance") is False:
        out += "  [other instance of this peripheral]"
    return out


@tool(LOCAL)
def docs_add(path: str, kind: str = "") -> str:
    """Index a PDF, or every PDF in a folder, so it can be searched. Takes seconds even for a 1,700-page manual.

    kind is guessed from the file; override with reference, datasheet, programming, errata, user, schematic, appnote or other.
    """
    p = profile.resolve(path)
    files = sorted(p.rglob("*.pdf")) if p.is_dir() else [p]
    if not files:
        return f"No PDF files in {p}"
    out = []
    for f in files[:60]:
        try:
            d = docs.ingest(db(), f, kind or None)
        except Exception as e:  # one broken PDF should not stop the folder
            out.append(f"{f.name}: failed, {e}")
            continue
        line = f"{d['name']}: {d['kind']}, {d['pages']} pages, {d['registers_indexed']} register definitions"
        if d["textless"] > d["pages"] / 2:
            line += " (WARNING: most pages have no text layer, so search can't see them. Use doc_image.)"
        out.append(line + (f" ({d['note']})" if d.get("note") else ""))
    if len(files) > 60:
        out.append(f"Stopped at 60 of {len(files)} files.")
    return "\n".join(out)


@tool()
def docs_list() -> str:
    """List the indexed documents with their kind, revision and page count."""
    rows = docs.listing(db())
    if not rows:
        return "Nothing is indexed yet. Ask the user where the PDFs are, then call docs_add with that folder."
    kinds = {r["kind"] for r in rows}
    out = [f"{r['name']}: {r['kind']}, rev {r['revision'] or '?'}, {r['pages']} pages. {r['title']}" for r in rows]
    missing = [k for k in ("reference", "datasheet", "programming", "errata") if k not in kinds]
    if missing:
        out.append(f"Not indexed: {', '.join(missing)}. Say so if an answer would depend on one of them.")
    return "\n".join(out)


@tool(LOCAL)
def docs_remove(doc: str) -> str:
    """Remove a document from the index. The PDF itself is not touched."""
    docs.remove(db(), doc)
    return f"Removed {doc} from the index."


@tool(record=True)
def doc_search(query: str, doc: str = "", kind: str = "", limit: int = 5) -> str:
    """Search the manuals by keyword. Returns document, page, chapter path and a snippet, best first.

    This matches words, not meaning: use the manual's own terms and exact names (USART2_TX, HCLK, 'wait states'), and try a
    second wording if the first misses. For a register's definition use doc_register instead. Then open the page with doc_read.
    """
    rows = docs.search(db(), query, doc or None, kind or None, _chip(), max(1, min(limit, 15)))
    if not rows:
        return "No page matches. Try other words, or check docs_list for what is indexed."
    return "\n\n".join(f"{r['doc']} p.{r['page']}{_flag(r)}\n  {_short(r['section']) or '(no outline)'}\n  {r['snippet']}" for r in rows)


@tool(record=True)
def doc_register(name: str) -> str:
    """Find the page that defines a register, such as RCC_CFGR, TIM2_CR1, GPIOA_MODER or SCB_CFSR, and return that page.

    One manual often covers several chips with the same register name and different bits. The board profile's chip picks the
    right chapter, and pages for other parts are marked.
    """
    rows = docs.find_register(db(), name, _chip())
    if not rows:
        return f"No register heading matches '{name}'. Try doc_search, or svd_describe for the bit layout."
    top = rows[0]
    _, _, body = docs.read(db(), top["doc"], top["page"], top["page"])[0]
    start = max(0, body.find(top["title"][:40]))
    out = [f"{top['title']}: {top['doc']} p.{top['page']}{_flag(top)}\n  {top['section']}", "", body[start:start + 5000],
           f"\n(The definition may continue on p.{top['page'] + 1}.)"]
    if len(rows) > 1:
        out.append("Other matches: " + "; ".join(f"{r['doc']} p.{r['page']} {r['section'].split(' > ')[-1]}{_flag(r)}" for r in rows[1:]))
    if not _chip():
        out.append("No chip is set in the board profile, so check that this chapter covers yours.")
    return "\n".join(out)


@tool(record=True)
def doc_read(doc: str, first_page: int, last_page: int = 0, layout: bool = False) -> str:
    """Read up to 6 pages of a document as text.

    Set layout=true for tables (pin alternate functions, DMA request maps, electrical characteristics): it keeps columns lined up.
    Use doc_image for figures, timing diagrams and schematics.
    """
    last_page = last_page or first_page
    if last_page - first_page > 5:
        return "Error: read at most 6 pages at a time. Use doc_search or doc_outline to narrow it down."
    out = []
    for page, section, body in docs.read(db(), doc, first_page, last_page):
        if layout:
            body = docs.read_layout(db(), doc, page)
        out.append(f"=== {doc} p.{page} === {_short(section)}\n{body if body.strip() else '(no text on this page: use doc_image)'}")
    text = "\n\n".join(out)
    return text if len(text) <= 40000 else text[:40000] + "\n… cut at 40,000 characters. Read fewer pages."


@tool()
def doc_outline(doc: str, match: str = "", depth: int = 1) -> str:
    """Show a document's chapters with page numbers, or only the headings that contain `match`."""
    rows = docs.outline(db(), doc, match or None, depth)
    return "\n".join(f"{'  ' * lvl}{t}  p.{p}" for lvl, t, p in rows) or "No matching headings."


@tool()
def doc_image(doc: str, page: int, left: float = 0, top: float = 0, right: float = 1, bottom: float = 1):
    """See a page as an image: schematics, timing diagrams, clock trees, block diagrams, bit-field drawings.

    The four numbers crop the page, as fractions from its top-left corner. Schematic text is small: look at the whole page once,
    then crop in to read pin numbers and values.
    """
    return Image(data=docs.render(db(), doc, page, (left, top, right, bottom)), format="png")


@tool()
def schematic_find(doc: str, label: str, show: int = 1):
    """Find a net, pin or part label (PB12, U3, SPI1_SCK) in a schematic PDF and return a close-up around it.

    Lists every place the label appears. `show` picks which of them to picture. A net usually appears on several sheets, so check
    each one before saying what it connects to.
    """
    hits = docs.locate(db(), doc, label)
    if not hits:
        return (f"'{label}' has no text match in {doc}. The drawing may be outlined or scanned: look at the pages with doc_image.")
    listing = "\n".join(f"{i}. p.{h['page']} at x={h['x']}, y={h['y']}: {h['context']}" for i, h in enumerate(hits, 1))
    i = max(1, min(show, len(hits)))
    h = hits[i - 1]
    x, y = min(max(h["x"], 0.0), 1.0), min(max(h["y"], 0.0), 1.0)
    box = (max(0, x - 0.16), max(0, y - 0.13), min(1, x + 0.16), min(1, y + 0.13))
    return [f"{listing}\n\nShowing match {i}, page {h['page']}.", Image(data=docs.render(db(), doc, h["page"], box, 1100), format="png")]


@tool(record=True)
def netlist_query(query: str) -> str:
    """Trace a connection in the exported netlist: a net name, a part ('U3'), or a pin ('U1.PA5' or 'PA5').

    Set `netlist` in the board profile first. This is exact, so prefer it to reading the schematic drawing when it exists.
    """
    p = profile.resolve(profile.load().get("netlist"))
    if not p:
        return "Error: no netlist in the board profile. Use schematic_find on the schematic PDF, or export a netlist and set it."
    return netlist.query(netlist.load(p), query)


@tool(record=True)
def svd_describe(name: str) -> str:
    """Describe a peripheral, register or field from the chip's SVD file: address, access, reset value and bit layout. No board needed."""
    p = profile.resolve(profile.load().get("svd"))
    if not p:
        return "Error: no SVD file in the board profile."
    s = svd.load(p)
    per, reg, fld = s.find(name)
    if reg is None:
        lines = [f"{per.name} at {per.base:#010x}: {per.desc}"]
        lines += [f"  +{r.offset:#05x} {r.name}: {r.desc[:80]}" for r in sorted(per.registers.values(), key=lambda r: r.offset)[:150]]
        return "\n".join(lines)
    lines = [f"{reg.full_name} at {reg.address:#010x}, {reg.size}-bit, access {reg.access or '?'}, "
             f"reset {'?' if reg.reset is None else hex(reg.reset)}: {reg.desc}"]
    if reg.read_side_effect:
        lines.append(f"  Reading has a side effect: {reg.read_side_effect}.")
    for f in ([fld] if fld else reg.fields):
        lines.append(f"  {f.bits:>8} {f.name}: {f.desc}")
        lines += [f"             {v} = {d}" for v, d in f.enums.items()]
    return "\n".join(lines)


@tool(LOCAL)
def board_profile(changes: dict[str, str] | None = None) -> str:
    """Read the board profile, or update it with `changes`. Both servers use it, and it is what makes answers fit this board.

    Fields: chip, board, backend, gdb_address, gdb_server, probe_uid, elf, svd, netlist, rtos, serial_port, serial_baud, halt_ok,
    safety_notes. An empty value removes a field. Only set halt_ok or safety_notes from what the user said about the hardware.
    """
    data = profile.update(changes) if changes else profile.load()
    if not data:
        return "The board profile is empty. Fields:\n" + "\n".join(f"  {k}: {v}" for k, v in profile.FIELDS.items())
    out = [f"{k} = {v}" for k, v in data.items()]
    for k in ("elf", "svd", "netlist"):
        if data.get(k) and not profile.resolve(data[k]).exists():
            out.append(f"WARNING: the {k} file does not exist: {profile.resolve(data[k])}")
    return "\n".join(out)


def main() -> None:
    server.run("stdio")


if __name__ == "__main__":
    main()
