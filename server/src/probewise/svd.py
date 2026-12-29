"""CMSIS-SVD reader: peripherals, registers, bit fields and interrupt names."""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path


def _int(s: str | None, default: int | None = None) -> int | None:
    if s is None:
        return default
    s = s.strip().lower()
    if s in ("true", "false"):
        return int(s == "true")
    if s.startswith("#"):
        return int(s[1:].replace("x", "0"), 2)
    if s.startswith("0b"):
        return int(s[2:].replace("x", "0"), 2)
    return int(s, 0) if not re.fullmatch(r"0\d+", s) else int(s, 10)


def _clean(s: str | None) -> str:
    return re.sub(r"\s+", " ", s or "").strip()


@dataclass
class Field:
    name: str
    lsb: int
    width: int
    desc: str = ""
    access: str = ""
    read_action: str = ""
    enums: dict[int, str] = field(default_factory=dict)

    def get(self, value: int) -> int:
        return (value >> self.lsb) & ((1 << self.width) - 1)

    @property
    def bits(self) -> str:
        return f"[{self.lsb}]" if self.width == 1 else f"[{self.lsb + self.width - 1}:{self.lsb}]"


@dataclass
class Register:
    peripheral: "Peripheral"
    name: str
    offset: int
    size: int
    desc: str
    reset: int | None
    access: str
    read_action: str
    fields: list[Field]

    @property
    def address(self) -> int:
        return self.peripheral.base + self.offset

    @property
    def full_name(self) -> str:
        return f"{self.peripheral.name}.{self.name}"

    @property
    def read_side_effect(self) -> str:
        """Why reading this register changes the hardware, or '' if it doesn't."""
        if self.read_action:
            return f"the SVD marks readAction={self.read_action}"
        for f in self.fields:
            if f.read_action:
                return f"the SVD marks field {f.name} readAction={f.read_action}"
        # ST's SVD files rarely fill readAction in, so cover the well-known cases.
        p, r = self.peripheral.name.upper(), self.name.upper()
        if re.match(r"(LP)?US?ART|USART", p) and r in ("DR", "RDR"):
            return "reading it pops the receive data and clears RXNE"
        if re.match(r"(LP)?US?ART", p) and r == "SR":
            return "reading SR then DR clears the error flags"
        if p.startswith("SPI") and r in ("DR", "RXDR"):
            return "reading it pops the receive data"
        if p.startswith("I2C") and r in ("DR", "RXDR", "SR1", "SR2"):
            return "reading it can clear ADDR or RXNE and release the bus"
        if p.startswith("ADC") and r == "DR":
            return "reading it clears EOC"
        if "FDCAN" in p and r == "PSR":
            return "reading it resets the last-error code"
        if re.match(r"(USB_)?OTG", p) and r.endswith("GRXSTSP"):
            return "reading it pops the receive status FIFO"
        return ""


@dataclass
class Peripheral:
    name: str
    group: str
    base: int
    desc: str
    registers: dict[str, Register] = field(default_factory=dict)


class Svd:
    def __init__(self, path: Path):
        root = ET.parse(path).getroot()
        self.path = path
        self.device = _clean(root.findtext("name"))
        self.prio_bits = _int(root.findtext("cpu/nvicPrioBits"))
        self.cpu = _clean(root.findtext("cpu/name"))
        self._defaults = {k: root.findtext(k) for k in ("size", "resetValue", "access")}
        self.peripherals: dict[str, Peripheral] = {}
        self.interrupts: dict[int, str] = {}
        nodes = {p.findtext("name").strip(): p for p in root.iterfind("peripherals/peripheral")}
        for name, node in nodes.items():
            src = node
            parent = node.get("derivedFrom")
            seen = {name}
            while src.find("registers") is None and parent and parent in nodes and parent not in seen:
                seen.add(parent)
                src = nodes[parent]
                parent = src.get("derivedFrom")
            group = _clean(node.findtext("groupName") or src.findtext("groupName") or name)
            p = Peripheral(name, group, _int(node.findtext("baseAddress")),
                           _clean(node.findtext("description") or src.findtext("description")))
            dflt = dict(self._defaults)
            for k in dflt:
                dflt[k] = node.findtext(k) or src.findtext(k) or dflt[k]
            regs = src.find("registers")
            if regs is not None:
                self._load_regs(p, regs, 0, "", dflt)
            self.peripherals[name.upper()] = p
            for i in node.iterfind("interrupt"):
                n = _int(i.findtext("value"))
                self.interrupts.setdefault(n, _clean(i.findtext("name")))

    @staticmethod
    def _expand(node) -> list[tuple[str, int]]:
        """(index text, extra offset) for each element of a dim array."""
        dim = _int(node.findtext("dim"))
        if not dim:
            return [("", 0)]
        inc = _int(node.findtext("dimIncrement"), 0)
        idx = node.findtext("dimIndex")
        if idx and "," in idx:
            names = [x.strip() for x in idx.split(",")]
        elif idx and (m := re.fullmatch(r"\s*(\d+)-(\d+)\s*", idx)):
            names = [str(x) for x in range(int(m[1]), int(m[2]) + 1)]
        elif idx and (m := re.fullmatch(r"\s*([A-Z])-([A-Z])\s*", idx)):
            names = [chr(c) for c in range(ord(m[1]), ord(m[2]) + 1)]
        else:
            names = [str(x) for x in range(dim)]
        return [(names[i], i * inc) for i in range(min(dim, len(names)))]

    def _load_regs(self, p: Peripheral, parent, base: int, prefix: str, dflt: dict) -> None:
        by_name = {r.findtext("name"): r for r in parent.iterfind("register")}
        for r in parent.iterfind("register"):
            src = by_name.get(r.get("derivedFrom"), r)
            pick = lambda k: r.findtext(k) if r.findtext(k) is not None else (src.findtext(k) if src.findtext(k) is not None else dflt.get(k))
            for idx, extra in self._expand(r):
                name = prefix + r.findtext("name").strip().replace("[%s]", idx).replace("%s", idx)
                reg = Register(p, name, base + _int(r.findtext("addressOffset")) + extra, _int(pick("size"), 32),
                               _clean(pick("description")), _int(pick("resetValue")), _clean(pick("access")),
                               _clean(pick("readAction")), self._load_fields(r if r.find("fields") is not None else src))
                p.registers[name.upper()] = reg
        for c in parent.iterfind("cluster"):
            for idx, extra in self._expand(c):
                name = c.findtext("name").strip().replace("[%s]", idx).replace("%s", idx)
                self._load_regs(p, c, base + _int(c.findtext("addressOffset")) + extra, f"{prefix}{name}_", dflt)

    @staticmethod
    def _load_fields(node) -> list[Field]:
        out = []
        for f in node.iterfind("fields/field"):
            if f.findtext("bitRange"):
                hi, lo = (int(x) for x in f.findtext("bitRange").strip(" []").split(":"))
            elif f.findtext("lsb") is not None:
                lo, hi = _int(f.findtext("lsb")), _int(f.findtext("msb"))
            else:
                lo = _int(f.findtext("bitOffset"))
                hi = lo + _int(f.findtext("bitWidth"), 1) - 1
            enums = {}
            for e in f.iterfind("enumeratedValues/enumeratedValue"):
                v = e.findtext("value")
                if v is not None:
                    label = _clean(e.findtext("name"))
                    d = _clean(e.findtext("description"))
                    enums[_int(v)] = f"{label}: {d}" if d and d.lower() != label.lower() else label
            for idx, extra in Svd._expand(f):
                out.append(Field(f.findtext("name").strip().replace("%s", idx), lo + extra, hi - lo + 1,
                                 _clean(f.findtext("description")), _clean(f.findtext("access")),
                                 _clean(f.findtext("readAction")), enums))
        return Svd._merge_split(sorted(out, key=lambda x: -x.lsb))

    @staticmethod
    def _merge_split(fields: list[Field]) -> list[Field]:
        """Some ST files list a 9-bit number as nine fields, PLLN0 to PLLN8. Put it back together so it reads as one value."""
        by = {f.name: f for f in fields}
        for f in list(fields):
            m = re.fullmatch(r"(\D*[A-Za-z])0", f.name)
            if not m or f.width != 1 or m[1] in by:
                continue
            run = [f]
            while (n := by.get(f"{m[1]}{len(run)}")) and n.width == 1 and n.lsb == f.lsb + len(run) and n.desc == f.desc:
                run.append(n)
            # One bit per pin or line (ODR0..ODR15) looks the same but is not a number.
            if 2 <= len(run) <= 12 and not re.match(r"(I|O)DR|OT|B[SR]|LCK|MR|TR|ER|FR|PR|SWIER", m[1]):
                fields[fields.index(run[-1])] = Field(m[1], f.lsb, len(run), f.desc, f.access)
                for r in run[:-1]:
                    fields.remove(r)
        return fields

    def find(self, query: str) -> tuple[Peripheral, Register | None, Field | None]:
        """Resolve 'RCC', 'RCC.CFGR', 'RCC_CFGR' or 'RCC.CFGR.SW'."""
        q = query.strip().upper().replace("->", ".")
        parts = q.split(".")
        per = self.peripherals.get(parts[0])
        if per is None and len(parts) == 1:
            # PERIPH_REG with underscores: longest peripheral name wins.
            for name in sorted(self.peripherals, key=len, reverse=True):
                if q.startswith(name + "_"):
                    per, parts = self.peripherals[name], [name, q[len(name) + 1:]]
                    break
        if per is None:
            near = [n for n in self.peripherals if n.startswith(parts[0][:3])][:12]
            raise KeyError(f"No peripheral matches '{query}' in {self.device}. Similar: {near or sorted(self.peripherals)[:20]}")
        if len(parts) == 1:
            return per, None, None
        rname = parts[1]
        reg = per.registers.get(rname) or per.registers.get(f"{per.name.upper()}_{rname}") or per.registers.get(f"{per.group.upper()}_{rname}")
        if reg is None:
            raise KeyError(f"{per.name} has no register '{rname}'. It has: {sorted(per.registers)[:60]}")
        if len(parts) == 2:
            return per, reg, None
        for f in reg.fields:
            if f.name.upper() == parts[2]:
                return per, reg, f
        raise KeyError(f"{reg.full_name} has no field '{parts[2]}'. It has: {[f.name for f in reg.fields]}")

    def at(self, address: int) -> Register | None:
        for p in self.peripherals.values():
            if 0 <= address - p.base < 0x1000:
                for r in p.registers.values():
                    if r.address == address:
                        return r
        return None


@lru_cache(maxsize=2)
def _load(path: str, mtime: float) -> Svd:
    return Svd(Path(path))


def load(path: Path) -> Svd:
    if not path.exists():
        raise FileNotFoundError(f"SVD file not found: {path}")
    return _load(str(path), path.stat().st_mtime)


def decode(reg: Register, value: int) -> list[str]:
    out = []
    for f in reg.fields:
        v = f.get(value)
        text = f"  {f.bits:>8} {f.name} = {v if f.width < 4 else hex(v)}"
        if v in f.enums:
            text += f"  ({f.enums[v]})"
        elif f.desc and f.desc.lower() != f.name.lower():
            text += f"  -- {f.desc[:90]}"
        out.append(text)
    return out
