"""PreToolUse hook: stop what can't be undone, and ask before anything that changes the board.

It only ever tightens permissions. For everything else it stays silent and the normal rules apply.
"""
import json
import os
import re
import sys
import tomllib
from pathlib import Path

# Refused outright: these lock or wear out silicon permanently.
NEVER = [
    (r"\brdp\s*=\s*(0x)?cc\b", "RDP level 2 permanently locks the debug port. It can never be undone, even by ST"),
    (r"\botp\b.*\b(write|lock|program)\b|\bfuse\s+(prog|override|lock)\b|\bstm32key\s+fuse\b", "one-time-programmable fuses can't be cleared"),
    (r"\bespefuse(\.py)?\b.*\b(burn|write|set)[-_]|\bidf\.py\b.*\befuse[-_](burn|write)", "burning ESP32 eFuses can never be undone"),
    (r"\bpicotool\s+otp\s+(set|load|permissions|white-label)\b", "RP2350 one-time-programmable memory can't be cleared"),
]
# Always confirmed, whatever the settings: these replace or wipe what is on the board.
ALWAYS_ASK = [
    (r"STM32_Programmer(_CLI|\.sh|\.exe)?\b.*\s(-ob|--optionbytes|-e|--erase|-w|--write|-d|--download|-rdu|-tzenreg)\b", "it writes or erases flash or option bytes"),
    (r"\bst-flash\b.*\b(write|erase)\b", "it writes or erases flash"),
    (r"\bopenocd\b.*\b(program|flash\s+(write|erase|protect)|mass_erase|program_esp|options_write|lock|unlock)\b", "it writes, erases or protects flash"),
    (r"\bpyocd\s+(flash|load|erase)\b", "it writes or erases flash"),
    (r"\bprobe-rs\s+(download|run|erase|reset|attach.*--rtt)\b|\bcargo\s+(flash|embed)\b", "it writes flash or restarts the board"),
    (r"\b(nrfjprog|nrfutil)\b.*(--recover|--eraseall|--program|--sectorerase|\brecover\b|\bprogram\b|\berase\b)", "it writes or erases flash"),
    (r"\bJLink(Exe|\.exe)?\b.*-CommandFile", "a J-Link script can flash, erase or unlock the chip. Read the script first"),
    (r"\bwest\s+flash\b", "it writes flash"),
    (r"\besptool(\.py)?\b.*\b(write|erase)[-_](flash|region|mem)\b", "it writes or erases flash"),
    (r"\bidf\.py\b.*\b((app|bootloader|partition-table|encrypted|encrypted-app|otadata)[-_])?(flash|erase[-_]flash|erase[-_]otadata)\b", "it writes or erases flash"),
    (r"\b(parttool|otatool)(\.py)?\b.*\b(write|erase|switch)_", "it rewrites a flash partition"),
    (r"\bavrdude\b.*\s-(U\s*\S*:w:|e\b)|\bavrdude\b.*\s-U\s*(l?h?e?fuse|lock)\S*:w", "it writes flash, EEPROM, fuses or lock bits. A wrong fuse can lock out the programmer"),
    (r"\b(wlink|wchisp|minichlink)\b.*(\b(flash|erase|unprotect|config)\b|\s-[wuEpPD])", "it writes or erases flash, or changes protection"),
    (r"\bpicotool\s+(load|erase|reboot)\b", "it writes flash or restarts the board"),
    (r"\b(platformio|pio)\s+run\b.*(-t|--target)[\s=]*(upload|erase|program|fuses|bootloader)|\barduino-cli\s+(upload|burn-bootloader|compile\b.*\s(-u|--upload))\b", "it writes flash"),
    (r"\bmake\b.*\bflash\b|\bninja\b.*\bflash\b|--target\s+flash\b", "this build target writes flash"),
    (r"\bdd\b.*\bof=/dev/|\bbmaptool\s+copy\b|\buuu\b|\bwic\s+write\b", "it overwrites a whole storage device. Check the device name"),
]
UBOOT = r"\b(mmc|nand|sf|ubi)\s+(erase|write|part)|\bsaveenv\b|\benv\s+default\b|\bmkfs|\bdd\b.*of=/dev/|\bflash_erase|\breboot\b|\bfw_setenv\b"
WRITES = {"mem_write", "reg_write", "rtt_write"}
RUN_CONTROL = {"target_control", "breakpoint"}


def out(decision: str, reason: str) -> None:
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": decision, "permissionDecisionReason": reason}}))
    sys.exit(0)


def profile(cwd: str) -> dict:
    root = Path(os.environ.get("CLAUDE_PROJECT_DIR") or cwd or ".")
    try:
        return tomllib.loads((root / ".probewise" / "board.toml").read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return {}


def main() -> None:
    try:
        event = json.load(sys.stdin)
    except json.JSONDecodeError:
        return
    tool, args = event.get("tool_name", ""), event.get("tool_input") or {}
    confirm = os.environ.get("CLAUDE_PLUGIN_OPTION_CONFIRM_WRITES", "true").lower() not in ("false", "0", "no")

    if tool in ("Bash", "PowerShell"):
        cmd = re.sub(r"\\\n", " ", args.get("command", ""))
        for rx, why in NEVER:
            if re.search(rx, cmd, re.I | re.S):
                out("deny", f"Blocked by probewise: {why}. If the user really wants this, they should type it themselves.")
        for rx, why in ALWAYS_ASK:
            if re.search(rx, cmd, re.I):
                out("ask", f"probewise: {why}.")
        return

    name = tool.rsplit("__", 1)[-1]
    board = profile(event.get("cwd", ""))
    note = f" Board notes: {board['safety_notes']}" if board.get("safety_notes") else ""
    sent = str(args.get("send") or args.get("command") or args.get("text") or "")
    if name in ("serial_exchange", "linux_console_run", "rtt_write") and sent:
        for rx, why in NEVER:
            if re.search(rx, sent, re.I):
                out("deny", f"Blocked by probewise: {why}. If the user really wants this, they should type it themselves.")
        if re.search(UBOOT, sent, re.I):
            out("ask", f"probewise: this command changes the board's storage or restarts it: {sent[:200]}.{note}")
    if name == "flash_program":
        out("ask", f"probewise: replace the firmware on the board with {args.get('image') or board.get('elf') or 'the profile image'}?{note}")
    if not confirm:
        return
    if name in WRITES or (name in ("serial_exchange", "linux_console_run") and sent):
        out("ask", f"probewise: change the board's state ({name}).{note}")
    stops = (name in RUN_CONTROL and args.get("action") != "resume" and args.get("enable") is not False) or \
            (name == "probe_connect" and args.get("under_reset")) or (name == "cpu_profile" and args.get("may_halt")) or (name == "rtos_report" and args.get("hold"))
    if stops and board.get("halt_ok") is not True:
        out("ask", f"probewise: {name} stops or resets the CPU, which freezes whatever it controls. "
                   f"Set halt_ok = true in the board profile to stop being asked.{note}")


if __name__ == "__main__":
    main()
