"""SessionStart hook: tell the agent what is on the bench and the few rules that always apply."""
import json
import os
import sys
import tomllib
from pathlib import Path

RULES = """This is an embedded project. The probewise plugin can reach the board and search its manuals.
- Take register names, bit positions, limits and pin functions from the manuals or SVD (doc_register, doc_search, svd_describe), never from memory. Cite document and page.
- One manual often covers several chips. Check that the chapter names this chip, and check the errata sheet before blaming the code.
- Diagnose from evidence on the target (fault_report, rtos_report, irq_report, reg_read) before changing code. After a fix, show it working on the target.
- When you have found a cause, or the user asks where the problem is, draw it with debug_map (show-root-cause skill).
- Say what you verified on hardware, what only compiled, and what you assume.
- Halting the CPU freezes motors, power stages and radios. Respect safety_notes and halt_ok."""
MARKERS = ("*.ioc", "west.yml", "prj.conf", "platformio.ini", "sdkconfig", "sdkconfig.defaults", "*.ld", "*.uvprojx", "FreeRTOSConfig.h", "conf/bblayers.conf", "Core/Inc/FreeRTOSConfig.h")


def main() -> None:
    try:
        cwd = json.load(sys.stdin).get("cwd", "")
    except json.JSONDecodeError:
        cwd = ""
    root = Path(os.environ.get("CLAUDE_PROJECT_DIR") or cwd or ".")
    f = root / ".probewise" / "board.toml"
    if f.exists():
        try:
            data = tomllib.loads(f.read_text(encoding="utf-8"))
            text = RULES + "\nBoard profile: " + "; ".join(f"{k}={v}" for k, v in data.items())
        except tomllib.TOMLDecodeError as e:
            text = RULES + f"\nThe board profile {f} is broken: {e}"
    elif any(next(root.glob(m), None) for m in MARKERS):
        text = RULES + "\nThere is no board profile yet. Offer to run the board-setup skill."
    else:
        return
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": text}}))


if __name__ == "__main__":
    main()
