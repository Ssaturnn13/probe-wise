"""Rules about what may be written where. They hold whatever the agent is told."""
from __future__ import annotations

import os
import re

# Flash controllers of STM32 families. Their option bytes include read-out protection level 2,
# which permanently locks the debugger out, so raw register writes here are refused.
_FLASH_CTRL = {
    0x40023C00: "F2/F4/F7/L1", 0x40022000: "F0/F1/F3/G0/G4/L0/L4/L5/U5/H5/C0/WBA", 0x50022000: "secure alias",
    0x52002000: "H7", 0x58004000: "WB/WL",
}

# Fuse controllers, from soc/reg_base.h in ESP-IDF: ESP32, S2, S3, C2/C3, C6/H2, C5/C61, H4, H21, P4, S31.
_ESP_FUSES = (0x3FF5A000, 0x3F41A000, 0x60007000, 0x60008800, 0x600B0800, 0x600B4800, 0x600B1800, 0x600B4000, 0x5012D000, 0x20715000)
_ESP_CODE = ((0x3C000000, 0x3E000000), (0x3F400000, 0x3F41A000), (0x400D0000, 0x40370000), (0x42000000, 0x44000000))


def read_only() -> bool:
    return os.environ.get("PROBEWISE_READ_ONLY", "").lower() in ("1", "true", "yes")


def check_write(addr: int, length: int, svd=None, arch=None) -> str | None:
    """The reason this write is refused, or None if it may go ahead."""
    if read_only():
        return "the plugin is in read-only mode"
    end = addr + length - 1
    kind = arch.machine if arch else "arm"
    if svd:
        for p in svd.peripherals.values():
            if re.search(r"E_?FUSE|^OTP|OCOTP", p.name.upper()) and p.base <= end and addr < p.base + 0x1000:
                return f"{p.name} controls one-time-programmable fuses: a wrong write can't ever be undone"
    if kind == "avr":
        return None if 0x800000 <= addr and end < 0x810000 else "only data memory (0x800000 and up) can be written. Flash, EEPROM and fuses need avrdude"
    if kind != "arm":
        for base in _ESP_FUSES:
            if addr < base + 0x1000 and end >= base and (not arch.chip or arch.chip.startswith("ESP")):
                return "that is the fuse controller of an ESP32 chip: a burnt fuse can't ever be undone"
        for lo, hi in _ESP_CODE:
            if addr < hi and end >= lo and arch.chip.startswith("ESP") | (kind == "xtensa"):
                return "that is flash, mapped through the cache. Program it with idf.py flash"
    if end < 0x10000000:
        return ("that is flash (or a boot alias), not RAM. Program flash with flash_program or the vendor tool")
    if 0x1FF00000 <= end and addr <= 0x1FFFFFFF:
        return "that range holds option bytes, one-time-programmable memory and the ROM bootloader"
    if 0x08000000 <= addr < 0x10000000:
        return "that is flash. Program it with flash_program or the vendor tool"
    if svd:
        for p in svd.peripherals.values():
            if (p.group.upper() in ("FLASH", "NVMC", "FTFA", "FTFE", "EFC") or kind == "riscv" and re.fullmatch(r"FMC|FLASH|SPI_?MEM\d?|SPI[01]", p.name.upper())) and addr < p.base + 0x400 and end >= p.base:
                return f"{p.name} is the flash controller: a wrong write can erase the chip or lock the debugger out for good"
    if 0x40000000 <= addr < 0x60000000:
        for base, fam in _FLASH_CTRL.items():
            if kind == "arm" and addr < base + 0x400 and end >= base and (svd is None or svd.device.upper().startswith("STM32")):
                return f"that is the STM32 flash controller ({fam}): a wrong write can erase the chip or lock the debugger out for good"
    return None
