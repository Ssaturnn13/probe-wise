"""Just enough instruction decoding to follow direct calls and to check return addresses."""
from __future__ import annotations

import struct
from typing import Callable, Iterator

Code = Callable[[int, int], "bytes | None"]  # (address, length) -> bytes of the image, or None


def _sx(v: int, bits: int) -> int:
    return v - (1 << bits) if v >> (bits - 1) & 1 else v


# ---- RISC-V, 32-bit -----------------------------------------------------------------------

def _rv_jal(w: int) -> int:
    return _sx((w >> 31 & 1) << 20 | (w >> 12 & 0xFF) << 12 | (w >> 20 & 1) << 11 | (w >> 21 & 0x3FF) << 1, 21)


def _rv_cj(h: int) -> int:
    return _sx((h >> 12 & 1) << 11 | (h >> 11 & 1) << 4 | (h >> 9 & 3) << 8 | (h >> 8 & 1) << 10 | (h >> 7 & 1) << 6 | (h >> 6 & 1) << 7
               | (h >> 3 & 7) << 1 | (h >> 2 & 1) << 5, 12)


def _rv_pair(a: int, auipc: int, jalr: int) -> int | None:
    """Target of an auipc + jalr pair, the long form of a call."""
    if auipc & 0x7F == 0x17 and jalr & 0x707F == 0x67 and jalr >> 15 & 31 == auipc >> 7 & 31:
        return (a + (auipc & 0xFFFFF000) + _sx(jalr >> 20, 12)) & 0xFFFFFFFE
    return None


def _rv_calls(code: bytes, a: int) -> Iterator[int]:
    i, prev = 0, 0
    while i + 2 <= len(code):
        h = struct.unpack_from("<H", code, i)[0]
        if h & 3 == 3:
            if i + 4 > len(code):
                return
            w = struct.unpack_from("<I", code, i)[0]
            if w & 0x7F == 0x6F:
                yield a + i + _rv_jal(w)
            elif (to := _rv_pair(a + i - 4, prev, w)) is not None:
                yield to
            i, prev = i + 4, w
        else:
            if h & 0xE003 in (0x2001, 0xA001):  # c.jal, c.j
                yield a + i + _rv_cj(h)
            i, prev = i + 2, 0


def _rv_before(code: Code, ret: int) -> tuple[bool, int | None]:
    raw = code(ret - 4, 4)
    if raw is None or ret & 1:
        return False, None
    w, h = struct.unpack("<I", raw)[0], struct.unpack_from("<H", raw, 2)[0]
    if w & 0xFFF == 0x0EF:  # jal ra
        return True, ret - 4 + _rv_jal(w)
    if w & 0x7FFF == 0x00E7:  # jalr ra, possibly the second half of a pair
        pre = code(ret - 8, 4)
        return True, _rv_pair(ret - 8, struct.unpack("<I", pre)[0], w) if pre else None
    if h & 0xE003 == 0x2001:  # c.jal
        return True, ret - 2 + _rv_cj(h)
    return h & 0xF07F == 0x9002 and bool(h >> 7 & 31), None  # c.jalr


# ---- Xtensa -------------------------------------------------------------------------------

def _xt_call(b: bytes, a: int) -> int:
    return ((a & ~3) + (_sx(int.from_bytes(b[:3], "little") >> 6, 18) << 2) + 4) & 0xFFFFFFFF


def _xt_calls(code: bytes, a: int) -> Iterator[int]:
    i = 0
    while i + 3 <= len(code):
        op = code[i] & 15
        if op == 5:
            yield _xt_call(code[i:], a + i)
        i += 2 if 8 <= op <= 13 else 4 if op > 13 else 3


def _xt_before(code: Code, ret: int) -> tuple[bool, int | None]:
    raw = code(ret - 3, 3)
    if raw is None:
        return False, None
    if raw[0] & 15 == 5:
        return True, _xt_call(raw, ret - 3)
    return raw[0] & 0xCF == 0xC0 and raw[1] < 16 and raw[2] == 0, None  # callx


# ---- AVR ----------------------------------------------------------------------------------

def _avr_target(w: int, nxt: int, a: int) -> int | None:
    if w & 0xFE0C == 0x940C:  # call, jmp
        return ((w >> 4 & 31) << 17 | (w & 1) << 16 | nxt) * 2
    if w >> 13 == 0b110:  # rcall, rjmp
        return a + 2 + 2 * _sx(w & 0xFFF, 12)
    return None


def _avr_calls(code: bytes, a: int) -> Iterator[int]:
    ws = struct.unpack(f"<{len(code) // 2}H", code[:len(code) & ~1])
    i = 0
    while i < len(ws):
        w = ws[i]
        to = _avr_target(w, ws[i + 1] if i + 1 < len(ws) else 0, a + 2 * i)
        if to is not None:
            yield to
        i += 2 if w & 0xFE0C == 0x940C or w & 0xFC0F == 0x9000 else 1  # call, jmp, lds and sts take two words


def _avr_before(code: Code, ret: int) -> tuple[bool, int | None]:
    raw = code(ret - 4, 4)
    if raw is None or ret & 1:
        return False, None
    w1, w2 = struct.unpack("<HH", raw)
    if w1 & 0xFE0E == 0x940E:
        return True, _avr_target(w1, w2, ret - 4)
    if w2 >> 12 == 0xD:
        return True, _avr_target(w2, 0, ret - 2)
    return w2 in (0x9509, 0x9519), None  # icall, eicall


CALLS = {"riscv": _rv_calls, "xtensa": _xt_calls, "avr": _avr_calls}
BEFORE = {"riscv": (_rv_before, 2), "xtensa": (_xt_before, 3), "avr": (_avr_before, 2)}


def calls(machine: str, code: bytes, addr: int) -> Iterator[int]:
    """Targets of the direct calls and tail jumps in a function."""
    return CALLS[machine](code, addr)


def call_before(machine: str, code: Code, ret: int) -> tuple[bool, int | None]:
    """Is there a call just before this return address, and where does it lead if it is direct?"""
    return BEFORE[machine][0](code, ret)
