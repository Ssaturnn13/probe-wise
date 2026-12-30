"""The board profile: one small TOML file per project that says what is on the bench.

It lives at <project>/.probewise/board.toml, next to the manual index.
"""
from __future__ import annotations

import json
import os
import tomllib
from pathlib import Path

FIELDS = {
    "chip": "Exact part number, e.g. STM32F407VGT6 or ESP32-S3",
    "board": "Board name, e.g. STM32F4DISCOVERY",
    "backend": "pyocd (default, Arm only) or gdb (RISC-V, ESP32 and AVR need this one)",
    "gdb_address": "host:port of a running GDB server, when backend is gdb",
    "gdb_server": "openocd, stlink, jlink, blackmagic or qemu: selects the reset commands",
    "probe_uid": "Serial number of the probe, when several are plugged in",
    "elf": "Path to the firmware ELF, relative to the project",
    "svd": "Path to the chip's CMSIS-SVD file, relative to the project",
    "netlist": "Path to a KiCad or Protel netlist, relative to the project",
    "rtos": "freertos, zephyr, threadx or none",
    "serial_port": "Serial port wired to the board, e.g. COM5 or /dev/ttyACM0",
    "serial_baud": "Baud rate of that port",
    "halt_ok": "true if stopping the CPU is safe on this board, false if it drives something that must not freeze",
    "safety_notes": "What must not happen on this board, e.g. 'PA8 drives a motor'",
}
_BOOL = {"halt_ok"}
_INT = {"serial_baud"}


def project_dir() -> Path:
    return Path(os.environ.get("PROBEWISE_PROJECT") or os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd())


def bench_dir(create: bool = False) -> Path:
    d = project_dir() / ".probewise"
    if create:
        d.mkdir(parents=True, exist_ok=True)
        ignore = d / ".gitignore"
        if not ignore.exists():
            ignore.write_text("# board.toml is worth committing. These are local working files, and may hold private data.\n*.jsonl\ncaptures/\nreports/\ndocs.sqlite*\n",
                              encoding="utf-8")
    return d


def load() -> dict:
    f = bench_dir() / "board.toml"
    if not f.exists():
        return {}
    try:
        return tomllib.loads(f.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as e:
        raise ValueError(f"{f} is not valid TOML: {e}") from e


def update(values: dict) -> dict:
    unknown = set(values) - set(FIELDS)
    if unknown:
        raise ValueError(f"Unknown profile fields: {sorted(unknown)}. Known fields: {sorted(FIELDS)}")
    data = load()
    for k, v in values.items():
        if v is None or v == "":
            data.pop(k, None)
        elif k in _BOOL:
            if isinstance(v, str):
                if v.lower() not in ("true", "false"):
                    raise ValueError(f"{k} must be true or false")
                v = v.lower() == "true"
            data[k] = bool(v)
        elif k in _INT:
            data[k] = int(v)
        else:
            data[k] = str(v)
    lines = ["# Board profile for probewise. Safe to edit by hand and to commit."]
    for k in FIELDS:
        if k in data:
            v = data[k]
            # A JSON string is also a valid TOML basic string.
            lines.append(f"{k} = {json.dumps(v, ensure_ascii=False)}")
    (bench_dir(create=True) / "board.toml").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return data


def resolve(path: str | None) -> Path | None:
    """A path from the profile or a tool call, relative to the project."""
    if not path:
        return None
    p = Path(path).expanduser()
    return p if p.is_absolute() else project_dir() / p
