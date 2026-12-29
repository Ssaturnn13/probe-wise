#!/usr/bin/env python3
"""Show the real error behind a failed bitbake build, without printing a whole log.

usage: failed_task.py <build folder>
Finds the most recent console log, lists the tasks that failed, and prints the lines around the
first error in each task's own log.
"""
import re
import sys
from pathlib import Path

ERR = re.compile(r"(\berror\b[: ]|undefined reference|No such file|cannot find|FAILED|fatal:|QA Issue|not found|No rule to make|Traceback)", re.I)
NOISE = re.compile(r"-Werror|error\.(c|h|o)\b|0 errors|DEBUG:|strerror|ignored", re.I)


def excerpt(log: Path, context: int = 6, limit: int = 40) -> str:
    lines = [x for x in log.read_text(errors="replace").splitlines() if not x.startswith("DEBUG:")]
    hits = [i for i, x in enumerate(lines) if ERR.search(x) and not NOISE.search(x)]
    if not hits:
        return "\n".join(lines[-limit:])
    first = hits[0]
    return "\n".join(x[:400] for x in lines[max(0, first - context):first + limit - context])


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__)
        return 2
    build = Path(sys.argv[1])
    consoles = [p for p in build.glob("tmp*/log/cooker/*/*.log") if not p.is_symlink()]
    if not consoles:
        print(f"No bitbake console logs under {build}/tmp*/log/cooker. Is this the build folder?")
        return 1
    # Commands such as listtasks write a log too, so step back to the last build that failed.
    consoles.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    failed = [p for p in consoles if re.search(r"^ERROR:", p.read_text(errors="replace"), re.M)]
    if not failed:
        print(f"No errors in any of the {len(consoles)} build logs.")
        return 0
    console = failed[0]
    text = console.read_text(errors="replace")
    print(f"Build log: {console}")
    if console != consoles[0]:
        print(f"(bitbake has run {consoles.index(console)} time(s) since without errors, so this may already be fixed)")
    logs = list(dict.fromkeys(re.findall(r"Logfile of failure stored in: (\S+)", text)))
    if not logs:
        errors = [x for x in text.splitlines() if x.startswith("ERROR:")]
        print("\n".join(errors[:30]))
        return 0
    for x in logs[:5]:
        p = Path(x)
        task = p.name.removeprefix("log.").rsplit(".", 1)[0]
        print(f"\n=== {task} of {p.parent.parent.parent.name} {p.parent.parent.name}\n    {p}")
        print(excerpt(p) if p.exists() else "    (this log has been deleted: rerun the task)")
    if len(logs) > 5:
        print(f"\n… and {len(logs) - 5} more failed tasks")
    return 0


if __name__ == "__main__":
    sys.exit(main())
