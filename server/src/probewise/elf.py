"""Firmware ELF: symbols, source lines, and typed reads of C variables through DWARF."""
from __future__ import annotations

import bisect
import posixpath
import re
import struct
from functools import lru_cache
from pathlib import Path
from typing import Callable

from elftools.dwarf.descriptions import describe_form_class
from elftools.elf.elffile import ELFFile

from . import insn

AVR_DATA = 0x800000  # where avr-gcc and GDB put data memory, to tell it apart from flash
Reader = Callable[[int, int], bytes]


def _join(*parts: bytes) -> str:
    """Join paths as the compiler meant them, which may have been on Windows."""
    out = ""
    for p in parts:
        p = p.decode(errors="replace").replace("\\", "/")
        out = p if p.startswith("/") or p[1:3] == ":/" else f"{out}/{p}" if out and p else out or p
    return posixpath.normpath(out)


class Type:
    """A resolved C type. kind: base, pointer, struct, union, array, enum, func or void."""
    __slots__ = ("kind", "name", "size", "signed", "encoding", "target", "count", "members", "enums")

    def __init__(self, kind, name="", size=0, target=None, count=0, encoding=0):
        self.kind, self.name, self.size, self.target, self.count, self.encoding = kind, name, size, target, count, encoding
        self.members: dict[str, tuple[int, "Type", tuple | None]] = {}
        self.enums: dict[int, str] = {}

    def label(self) -> str:
        if self.kind == "pointer":
            return f"{self.target.label() if self.target else 'void'} *"
        if self.kind == "array":
            return f"{self.target.label()}[{self.count}]"
        return self.name or self.kind


class Elf:
    def __init__(self, path: Path):
        self.path = path
        self._f = open(path, "rb")
        self.elf = ELFFile(self._f)
        self.machine = {"EM_ARM": "arm", "EM_RISCV": "riscv", "EM_XTENSA": "xtensa", "EM_AVR": "avr"}.get(self.elf["e_machine"])
        if self.machine is None or self.elf.elfclass != 32 or not self.elf.little_endian:
            raise ValueError(f"{path.name} is for {self.elf['e_machine']} ({self.elf.elfclass}-bit). Supported: 32-bit Arm, 32-bit RISC-V, "
                             "Xtensa (ESP32 family) and AVR")
        self._mask = ~1 if self.machine == "arm" else ~0  # bit 0 of an Arm code address only marks Thumb
        self.ptr = 2 if self.machine == "avr" else 4
        self.symbols: dict[str, tuple[int, int, str]] = {}
        funcs, objs = [], []
        tab = self.elf.get_section_by_name(".symtab")
        if tab is None:
            raise ValueError(f"{path.name} has no symbol table. Use the unstripped ELF from the build folder.")
        for s in tab.iter_symbols():
            t, a, n = s["st_info"]["type"], s["st_value"], s.name
            if not n or n.startswith(("$", ".L")) or s["st_shndx"] == "SHN_UNDEF":
                continue
            if t == "STT_FUNC":
                self.symbols.setdefault(n, (a & self._mask, s["st_size"], "func"))
                funcs.append((a & self._mask, s["st_size"], n))
            elif t in ("STT_OBJECT", "STT_NOTYPE", "STT_TLS"):
                self.symbols.setdefault(n, (a, s["st_size"], "object"))
                if t == "STT_OBJECT":
                    objs.append((a, s["st_size"], n))
        self._funcs, self._objs = sorted(funcs), sorted(objs)
        if self.machine != "arm":
            self._add_untyped(tab)
        self.dwarf = self.elf.get_dwarf_info() if self.elf.has_dwarf_info() else None
        self._types: dict[int, Type] = {}
        self._vars: dict[str, tuple[int, object]] | None = None
        self._named: dict[str, object] | None = None
        self._gone: set[str] = set()
        self._lines: list[tuple[int, int, str, int]] | None = None

    def _add_untyped(self, tab) -> None:
        """Handlers written in assembly often carry no function type. Take those labels too, where no typed function covers them."""
        code = {i for i, s in enumerate(self.elf.iter_sections()) if s["sh_flags"] & 4}
        found = sorted((s["st_value"], s.name) for s in tab.iter_symbols()
                       if s["st_info"]["type"] == "STT_NOTYPE" and s["st_shndx"] in code and s.name and not s.name.startswith((".L", "$"))
                       and not re.search(r"_(start|end|base|text)$", s.name) and not self.function_at(s["st_value"]))
        starts = sorted({a for a, _, _ in self._funcs} | {a for a, _ in found})
        for a, n in found:
            i = bisect.bisect_right(starts, a)
            size = min(starts[i] - a, 0x1000) if i < len(starts) else 0x100
            self.symbols[n] = (a, size, "func")
            self._funcs.append((a, size, n))
        self._funcs.sort()

    # ---- addresses
    @staticmethod
    def _within(table, addr):
        i = bisect.bisect_right(table, (addr, 1 << 40, "")) - 1
        # Aliases share an address, so look back past zero-sized neighbours.
        while i >= 0 and addr - table[i][0] < 0x20000:
            a, size, n = table[i]
            if a <= addr < a + max(size, 1):
                return a, size, n
            i -= 1
        return None

    def function_at(self, addr: int):
        return self._within(self._funcs, addr & self._mask)

    def object_at(self, addr: int):
        return self._within(self._objs, addr)

    def where(self, addr: int) -> str:
        """'main+0x12 (main.c:40)' for code, 'buffer+0x4' for data, else the bare address."""
        f = self.function_at(addr)
        if f:
            line = self.line_at(addr)
            off = (addr & self._mask) - f[0]
            return f"{f[2]}{f'+{off:#x}' if off else ''}{f' ({line})' if line else ''}"
        o = self.object_at(addr)
        if o:
            return f"{o[2]}{f'+{addr - o[0]:#x}' if addr != o[0] else ''}"
        return f"{addr:#010x}"

    def line_at(self, addr: int) -> str | None:
        if self._lines is None:
            self._lines = self._load_lines()
        addr &= self._mask
        i = bisect.bisect_right(self._lines, (addr, 1 << 40, "", 0)) - 1
        if i >= 0:
            lo, hi, name, line = self._lines[i]
            if lo <= addr < hi:
                return f"{name.rsplit('/', 1)[-1]}:{line}"
        return None

    def source_at(self, addr: int) -> tuple[str, int] | None:
        """The full path the compiler recorded, and the line."""
        if self.line_at(addr) is None:
            return None
        _, _, name, line = self._lines[bisect.bisect_right(self._lines, (addr & self._mask, 1 << 40, "", 0)) - 1]
        return name, line

    def sources(self, tail: str) -> list[str]:
        """Full paths of the compiled files whose path ends in `tail`."""
        self.line_at(0)
        return sorted({n for _, _, n, _ in self._lines if n == tail or n.endswith("/" + tail)})

    def _load_lines(self):
        out = []
        if not self.dwarf:
            return out
        for cu in self.dwarf.iter_CUs():
            lp = self.dwarf.line_program_for_CU(cu)
            if lp is None:
                continue
            files = lp["file_entry"]
            v5 = lp["version"] >= 5
            base = 0 if v5 else 1
            home = cu.get_top_DIE().attributes.get("DW_AT_comp_dir")
            home = home.value if home else b""
            dirs = list(lp["include_directory"]) if v5 else [home, *lp["include_directory"]]
            names = [_join(home, dirs[f.dir_index] if f.dir_index < len(dirs) else b"", f.name) for f in files]
            prev = None
            for e in lp.get_entries():
                st = e.state
                if st is None:
                    continue
                if prev is not None and st.address > prev[0]:
                    idx = prev[1] - base
                    if 0 <= idx < len(files):
                        out.append((prev[0], st.address, names[idx], prev[2]))
                prev = None if st.end_sequence else (st.address, st.file, st.line)
        out.sort()
        return out

    def code(self, addr: int, length: int) -> bytes | None:
        """Bytes of the image as linked, without touching the target."""
        for seg in self.elf.iter_segments("PT_LOAD"):
            a = seg["p_vaddr"]
            if a <= addr and addr + length <= a + seg["p_filesz"]:
                return seg.data()[addr - a:addr - a + length]
        return None

    @staticmethod
    def branch_target(addr: int, h: int, l: int) -> int | None:
        """Where a BL or an unconditional B.W at addr goes, or None for any other instruction."""
        if h >> 11 != 0b11110 or l & 0x9000 != 0x9000:
            return None
        s = (h >> 10) & 1
        i1, i2 = 1 - (((l >> 13) & 1) ^ s), 1 - (((l >> 11) & 1) ^ s)
        off = (i1 << 23) | (i2 << 22) | ((h & 0x3FF) << 12) | ((l & 0x7FF) << 1)
        return addr + 4 + off - (s << 24)

    @lru_cache(maxsize=512)
    def calls_from(self, name: str, depth: int = 3) -> frozenset[str]:
        """Functions reached by direct calls and tail jumps from a function. Calls through pointers are not seen."""
        starts = {a: n for a, _, n in self._funcs}
        seen: set[str] = set()
        todo = [(name, 0)]
        while todo:
            fn, d = todo.pop()
            sym = self.symbols.get(fn)
            if not sym or sym[2] != "func" or d >= depth:
                continue
            code = self.code(sym[0], sym[1] & self._mask)
            if not code:
                continue
            if self.machine != "arm":
                for to in insn.calls(self.machine, code, sym[0]):
                    n = starts.get(to)
                    if n and n not in seen:
                        seen.add(n)
                        todo.append((n, d + 1))
                continue
            hw = struct.unpack(f"<{len(code) // 2}H", code)
            i = 0
            while i < len(hw):
                wide = hw[i] >> 11 in (0b11101, 0b11110, 0b11111)
                if wide and i + 1 < len(hw):
                    n = starts.get(self.branch_target(sym[0] + i * 2, hw[i], hw[i + 1]))
                    if n and n not in seen:
                        seen.add(n)
                        todo.append((n, d + 1))
                i += 2 if wide else 1
        return frozenset(seen)

    # ---- DWARF types and variables
    def _need_dwarf(self):
        if not self.dwarf:
            raise ValueError(f"{self.path.name} has no debug information. Build with -g (it does not change the code that runs).")

    def _index(self):
        self._need_dwarf()
        self._vars, self._named = {}, {}
        for cu in self.dwarf.iter_CUs():
            for die in cu.get_top_DIE().iter_children():
                self._index_die(die)

    def _index_die(self, die):
        if die.tag == "DW_TAG_variable":
            spec = die
            if "DW_AT_specification" in die.attributes:
                spec = die.get_DIE_from_attribute("DW_AT_specification")
            nm = spec.attributes.get("DW_AT_name") or die.attributes.get("DW_AT_name")
            loc = die.attributes.get("DW_AT_location")
            if nm and loc and describe_form_class(loc.form) in ("exprloc", "block") and len(loc.value) == 5 and loc.value[0] == 0x03:
                addr = int.from_bytes(bytes(loc.value[1:5]), "little")
                src = die if "DW_AT_type" in die.attributes else spec
                name = nm.value.decode()
                # The linker drops unused variables but leaves their debug entry, pointing at 0.
                if addr or self.symbols.get(name, (1,))[0] == 0:
                    self._vars.setdefault(name, (addr, src))
                else:
                    self._gone.add(name)
        elif die.tag in ("DW_TAG_structure_type", "DW_TAG_union_type", "DW_TAG_typedef", "DW_TAG_enumeration_type"):
            nm = die.attributes.get("DW_AT_name")
            if nm and "DW_AT_declaration" not in die.attributes:
                name = nm.value.decode()
                # A struct wins over a typedef of the same name.
                if name not in self._named or die.tag != "DW_TAG_typedef":
                    self._named.setdefault(name, die)

    def type_named(self, *names: str) -> Type | None:
        if self._named is None:
            self._index()
        for n in names:
            if n in self._named:
                return self._type(self._named[n])
        return None

    def _type(self, die) -> Type:
        if die.offset in self._types:
            return self._types[die.offset]
        at = die.attributes
        name = at["DW_AT_name"].value.decode() if "DW_AT_name" in at else ""
        size = at["DW_AT_byte_size"].value if "DW_AT_byte_size" in at else 0
        inner = (lambda: self._type(die.get_DIE_from_attribute("DW_AT_type")) if "DW_AT_type" in at else Type("void", "void"))
        tag = die.tag
        if tag == "DW_TAG_base_type":
            t = Type("base", name, size, encoding=at["DW_AT_encoding"].value)
        elif tag == "DW_TAG_pointer_type":
            t = Type("pointer", name, size or self.ptr)
            self._types[die.offset] = t
            t.target = inner()
        elif tag in ("DW_TAG_structure_type", "DW_TAG_class_type", "DW_TAG_union_type"):
            if "DW_AT_declaration" in at and name:
                full = self._named.get(name) if self._named else None
                if full is not None and full.offset != die.offset and full.tag == tag:
                    return self._type(full)
            t = Type("union" if tag == "DW_TAG_union_type" else "struct", name, size)
            self._types[die.offset] = t
            for m in die.iter_children():
                if m.tag != "DW_TAG_member":
                    continue
                ma = m.attributes
                mt = self._type(m.get_DIE_from_attribute("DW_AT_type"))
                off = ma["DW_AT_data_member_location"].value if "DW_AT_data_member_location" in ma else 0
                bits = None
                if "DW_AT_bit_size" in ma:
                    bs = ma["DW_AT_bit_size"].value
                    if "DW_AT_data_bit_offset" in ma:
                        bo = ma["DW_AT_data_bit_offset"].value
                        off, bo = bo // 8, bo % 8
                    else:
                        bo = mt.size * 8 - bs - (ma["DW_AT_bit_offset"].value if "DW_AT_bit_offset" in ma else 0)
                    bits = (bo, bs)
                if "DW_AT_name" in ma:
                    t.members[ma["DW_AT_name"].value.decode()] = (off, mt, bits)
                else:  # anonymous struct or union: its members belong to the parent
                    for k, (o, x, b) in mt.members.items():
                        t.members.setdefault(k, (off + o, x, b))
        elif tag == "DW_TAG_array_type":
            dims = []
            for c in die.iter_children():
                if c.tag == "DW_TAG_subrange_type":
                    ca = c.attributes
                    if "DW_AT_count" in ca:
                        dims.append(ca["DW_AT_count"].value)
                    elif "DW_AT_upper_bound" in ca and isinstance(ca["DW_AT_upper_bound"].value, int):
                        n = ca["DW_AT_upper_bound"].value + 1
                        dims.append(0 if n >= 1 << 32 else n)
                    else:
                        dims.append(0)
            t = inner()
            for d in reversed(dims or [0]):
                t = Type("array", "", d * t.size, target=t, count=d)
        elif tag == "DW_TAG_enumeration_type":
            t = Type("enum", name, size or 4)
            for c in die.iter_children():
                if c.tag == "DW_TAG_enumerator":
                    t.enums[c.attributes["DW_AT_const_value"].value] = c.attributes["DW_AT_name"].value.decode()
        elif tag == "DW_TAG_subroutine_type":
            t = Type("func", "function")
        elif "DW_AT_type" in at or tag in ("DW_TAG_const_type", "DW_TAG_volatile_type"):
            base = inner()  # typedef, const, volatile, atomic
            if tag == "DW_TAG_typedef" and base.kind in ("struct", "union", "enum") and not base.name:
                base.name = name
            t = base
        else:
            t = Type("void", "void")
        self._types[die.offset] = t
        return t

    def variable(self, name: str) -> tuple[int, Type]:
        if self._vars is None:
            self._index()
        if name in self._vars:
            addr, die = self._vars[name]
            return addr, self._type(die.get_DIE_from_attribute("DW_AT_type"))
        if name in self._gone:
            raise KeyError(f"'{name}' exists in the source, but the linker removed it from {self.path.name} because nothing uses it")
        near = [n for n in self._vars if name.lower() in n.lower()][:15]
        extra = " It is in the symbol table without type information." if name in self.symbols else ""
        raise KeyError(f"No global or static variable '{name}' in {self.path.name}.{extra}" + (f" Similar: {near}" if near else ""))

    def evaluate(self, expr: str, read: Reader) -> tuple[int, Type, tuple | None]:
        """Resolve an lvalue such as 'q.items[2]->next' or '*(pxCurrentTCB)' or '(TCB_t *)0x20000100'."""
        e = expr.strip()
        if e.startswith("*"):
            addr, t, _ = self.evaluate(e[1:], read)
            if t.kind != "pointer":
                raise ValueError(f"'{e[1:]}' is not a pointer")
            return self._word(read, addr), t.target, None
        if m := re.fullmatch(r"\(\s*(?:struct\s+)?(\w+)\s*\*\s*\)\s*(0x[0-9a-fA-F]+|\d+)((?:->|\.).*)?", e):
            t = self.type_named(m[1])
            if t is None:
                raise KeyError(f"No type named '{m[1]}' in the debug information")
            addr, rest = int(m[2], 0), re.sub(r"^->", ".", m[3] or "")
        else:
            if (m := re.fullmatch(r"\((.*)\)", e)) and m[1].count("(") == m[1].count(")"):
                e = m[1]
            m = re.match(r"\w+", e)
            if not m:
                raise ValueError(f"Can't parse '{expr}'. Use forms like name, name.member, name[3], ptr->member, *ptr or (type *)0x20000000")
            addr, t = self.variable(m[0])
            rest = e[m.end():]
        bits = None
        while rest:
            if m := re.match(r"\s*\[\s*(\d+|0x[0-9a-fA-F]+)\s*\]", rest):
                i = int(m[1], 0)
                if t.kind == "pointer":
                    addr = self._word(read, addr)
                elif t.kind != "array":
                    raise ValueError(f"'{t.label()}' can't be indexed")
                elif t.count and i >= t.count:
                    raise ValueError(f"Index {i} is past the end of {t.label()}")
                t = t.target
                addr += i * t.size
            elif m := re.match(r"\s*(->|\.)\s*(\w+)", rest):
                if t.kind == "pointer":
                    addr, t = self._word(read, addr), t.target
                if t.kind not in ("struct", "union") or m[2] not in t.members:
                    raise KeyError(f"'{t.label()}' has no member '{m[2]}'. It has: {list(t.members)[:40]}")
                off, t, bits = t.members[m[2]]
                addr += off
            else:
                raise ValueError(f"Can't parse '{rest}' in '{expr}'")
            rest = rest[m.end():]
        return addr, t, bits

    def _word(self, read: Reader, addr: int) -> int:
        v = int.from_bytes(read(addr, self.ptr), "little")
        return v | AVR_DATA if self.machine == "avr" else v

    def scalar(self, raw: bytes, t: Type, bits=None):
        v = int.from_bytes(raw[:t.size], "little")
        if bits:
            v = (v >> bits[0]) & ((1 << bits[1]) - 1)
        if t.kind == "base":
            if t.encoding == 4 and t.size in (4, 8):
                return struct.unpack("<f" if t.size == 4 else "<d", raw[:t.size])[0]
            width = bits[1] if bits else t.size * 8
            if t.encoding in (5, 6) and v >> (width - 1):
                v -= 1 << width
        return v

    def render(self, addr: int, t: Type, read: Reader, bits=None, depth: int = 2, max_items: int = 16) -> str:
        if t.kind in ("base", "enum", "pointer"):
            v = self.scalar(read(addr, t.size), t, bits)
            if t.kind == "enum":
                return f"{t.enums.get(v, '?')} ({v})"
            if t.kind == "pointer":
                note = ""
                if self.machine == "avr" and t.target:  # code pointers hold word addresses
                    v = v * 2 if t.target.kind == "func" else v and v | AVR_DATA
                if v:
                    if t.target and t.target.kind == "base" and t.target.size == 1 and t.target.encoding in (6, 8) and "char" in t.target.name:
                        s = self.cstring(v, read)
                        note = f' "{s}"' if s else ""
                    else:
                        w = self.where(v)
                        note = f" <{w}>" if not w.startswith("0x") else ""
                return f"{v:#010x}{note}" if v else "NULL"
            if isinstance(v, float):
                return repr(v)
            if t.size == 1 and "char" in t.name and 32 <= v < 127:
                return f"{v} '{chr(v)}'"
            return f"{v}" if abs(v) < 10 else f"{v} ({v & ((1 << t.size * 8) - 1):#x})"
        if t.kind == "array":
            if t.target.kind == "base" and t.target.size == 1 and "char" in t.target.name and t.count:
                raw = read(addr, min(t.count, 128))
                s = raw.split(b"\0")[0]
                if s and all(32 <= c < 127 for c in s):
                    return f'"{s.decode()}"'
            if depth <= 0:
                return f"{t.label()} at {addr:#010x}"
            items = [self.render(addr + i * t.target.size, t.target, read, None, depth - 1, max_items) for i in range(min(t.count, max_items))]
            return "[" + ", ".join(items) + (f", … {t.count - max_items} more" if t.count > max_items else "") + "]"
        if t.kind in ("struct", "union"):
            if depth <= 0:
                return f"{{{t.label()} at {addr:#010x}}}"
            body = "\n".join(f"{k} = {self.render(addr + o, mt, read, b, depth - 1, max_items)}" for k, (o, mt, b) in t.members.items())
            return f"{t.label()} at {addr:#010x} {{\n" + "\n".join("  " + x for x in body.split("\n")) + "\n}"
        return f"{t.label()} at {addr:#010x}"

    @staticmethod
    def cstring(addr: int, read: Reader, limit: int = 64) -> str:
        try:
            raw = read(addr, limit)
        except Exception:
            return ""
        s = raw.split(b"\0")[0]
        return s.decode("ascii") if s and all(9 <= c < 127 for c in s) else ""


@lru_cache(maxsize=2)
def _load(path: str, mtime: float) -> Elf:
    return Elf(Path(path))


def load(path: Path) -> Elf:
    if not path.exists():
        raise FileNotFoundError(f"ELF file not found: {path}. Build the firmware first, or fix `elf` in the board profile.")
    return _load(str(path), path.stat().st_mtime)
