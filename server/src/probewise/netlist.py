"""Netlist reader: which chip pin goes to which part. KiCad (.net) and Protel/Altium formats."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Netlist:
    parts: dict[str, str] = field(default_factory=dict)  # ref -> value
    nets: dict[str, list[tuple[str, str, str]]] = field(default_factory=dict)  # net -> (ref, pin, pin name)

    def net_of(self, ref: str, pin: str) -> str | None:
        for n, nodes in self.nets.items():
            for r, p, name in nodes:
                if r.upper() == ref.upper() and pin.upper() in (p.upper(), name.upper(), *name.upper().split("/")):
                    return n
        return None


def _sexpr(text: str):
    stack, cur = [], []
    for m in re.finditer(r'\(|\)|"((?:[^"\\]|\\.)*)"|[^\s()"]+', text):
        t = m[0]
        if t == "(":
            stack.append(cur)
            cur = []
        elif t == ")":
            if not stack:
                raise ValueError("Unbalanced brackets in the netlist")
            stack[-1].append(cur)
            cur = stack.pop()
        else:
            cur.append(m[1].replace('\\"', '"') if m[1] is not None else t)
    if stack:
        raise ValueError("The netlist ends in the middle of an expression")
    return cur[0]


def _kids(node, tag):
    return [x for x in node if isinstance(x, list) and x and x[0] == tag]


def _val(node, tag, default=""):
    k = _kids(node, tag)
    return k[0][1] if k and len(k[0]) > 1 else default


def load(path: Path) -> Netlist:
    text = path.read_text(encoding="utf-8", errors="replace")
    n = Netlist()
    if text.lstrip().startswith("(export"):
        root = _sexpr(text)
        for c in (x for s in _kids(root, "components") for x in _kids(s, "comp")):
            n.parts[_val(c, "ref")] = _val(c, "value")
        for net in (x for s in _kids(root, "nets") for x in _kids(s, "net")):
            n.nets[_val(net, "name") or f"net-{_val(net, 'code')}"] = [
                (_val(x, "ref"), _val(x, "pin"), _val(x, "pinfunction")) for x in _kids(net, "node")]
    elif re.search(r"^\[\s*$", text, re.M) and re.search(r"^\(\s*$", text, re.M):
        # Protel: [ ref / footprint / value ] blocks, then ( net / ref-pin ... ) blocks.
        for block in re.findall(r"^\[\s*\n(.*?)^\]", text, re.M | re.S):
            ls = [x.strip() for x in block.split("\n")]
            n.parts[ls[0]] = ls[2] if len(ls) > 2 else ""
        for block in re.findall(r"^\(\s*\n(.*?)^\)", text, re.M | re.S):
            ls = [x.strip() for x in block.split("\n") if x.strip()]
            nodes = []
            for x in ls[1:]:
                ref, _, pin = x.partition(" ")[0].rpartition("-")
                nodes.append((ref, pin, ""))
            n.nets[ls[0]] = nodes
    else:
        raise ValueError(f"{path.name} is not a KiCad s-expression or Protel netlist. Export one of those from the schematic tool.")
    return n


def query(n: Netlist, q: str, limit: int = 40) -> str:
    """Accepts a net name, a part ('U3'), or a pin ('U1.PA5', 'U1-14' or just 'PA5')."""
    out: list[str] = []

    def show(net: str, mark: str = ""):
        nodes = ", ".join(f"{r}.{p}{f'({f})' if f else ''}{f' [{n.parts[r]}]' if n.parts.get(r) else ''}" for r, p, f in n.nets[net][:limit])
        extra = len(n.nets[net]) - limit
        out.append(f"{mark}{net}: {nodes}{f' … and {extra} more' if extra > 0 else ''}")

    q = q.strip()
    exact = [x for x in n.nets if x.upper().lstrip("/") == q.upper().lstrip("/")]
    for x in exact:
        show(x)
    m = re.fullmatch(r"([A-Za-z]+\d+)[.\-:](\S+)", q)
    if m and (net := n.net_of(m[1], m[2])):
        show(net, f"{q} is on ")
    ref = next((r for r in n.parts if r.upper() == q.upper()), None)
    if ref:
        out.append(f"{ref} = {n.parts[ref]}")
        for net, nodes in n.nets.items():
            for r, p, f in nodes:
                if r == ref and len(out) < limit:
                    others = [f"{a}.{b}" for a, b, _ in nodes if a != ref][:6]
                    out.append(f"  pin {p}{f' {f}' if f else ''} -> {net} ({', '.join(others) or 'nothing else'})")
    if not out:
        for net, nodes in n.nets.items():
            for r, p, f in nodes:
                if q.upper() in re.split(r"[/\-_ ]", f.upper()) + [f.upper()]:
                    show(net, f"{r} pin {p} ({f}) is on ")
        if not out:
            near = [x for x in n.nets if q.upper() in x.upper()][:20]
            for x in near:
                show(x)
    return "\n".join(out[:limit]) or f"Nothing in the netlist matches '{q}'."
