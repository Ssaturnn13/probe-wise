"""The debug map: what it may claim, and what it draws from real readings."""
import re

import pytest

LOG = "CFSR=0x00008200\n  Address: BFAR=0xc0000002\nWhere it was:\n  0x08000010 nowhere"


@pytest.fixture
def P(project):
    from probewise import evidence, probe_server
    (project / "main.c").write_text("int main(void) {\n\n  start();\n}\n")
    assert evidence.add("P", "fault_report", {}, LOG) == "P1"
    return probe_server


def steps(**cause):
    return [{"id": "s", "kind": "symptom", "text": "It hangs", "evidence": ["user: it <b>hangs</b>"]},
            {"id": "f", "kind": "finding", "text": "A read failed", "explains": ["s"], "evidence": ["P1: BFAR=0xc0000002"]},
            {"id": "c", "kind": "cause", "text": "Wrong pointer", "explains": ["f"], "evidence": ["main.c:3"], **cause}]


def test_a_proven_map(P, project):
    out = P.debug_map("The pointer is <wrong>", steps())
    assert out.startswith("CAUSE FOUND") and "main.c:3: start();" in out
    page = (project / ".probewise/reports/root-cause.html").read_text()
    assert "<mark>BFAR=0xc0000002</mark>" in page and "&lt;wrong&gt;" in page and "<b>hangs" not in page
    assert not re.search(r'(src|href)="(https?:)?//', page)
    assert "reports/" in (project / ".probewise/.gitignore").read_text()


@pytest.mark.parametrize("change, says", [
    ({"evidence": ["P1: BFAR=0xdeadbeef"]}, "is not in P1"),
    ({"evidence": ["P9: BFAR=0xc0000002"]}, "no reading P9"),
    ({"evidence": ["P1"]}, "needs the words"),
    ({"evidence": ["main.c:2"]}, "no code on line 2"),
    ({"evidence": ["other.c:2"]}, "No source file"),
    ({"evidence": ["user: I think so"]}, "a cause needs evidence"),
    ({"evidence": []}, "a cause needs evidence"),
    ({"explains": ["zz"]}, "not a step"),
    ({"explains": []}, "say in `explains`"),
    ({"kind": "ruled_out", "evidence": []}, "cite what rules it out"),
    ({"kind": "guess"}, "kind must be"),
])
def test_claims_without_support_are_refused(P, change, says):
    out = P.debug_map("x", steps(**change))
    assert out.startswith("Error:") and says in out, out


def test_circles_and_unread_boards_are_refused(P):
    s = steps()
    s[1]["explains"] = ["s", "g"]
    s.append({"id": "g", "kind": "finding", "text": "x", "explains": ["f"]})
    assert "in a circle" in P.debug_map("x", s)
    s = steps()
    s[1]["evidence"] = []
    assert "Nothing on the way to the cause was read" in P.debug_map("x", s)


def test_assumed_and_missing_causes_are_said_out_loud(P):
    s = steps(explains=["g"])
    s.append({"id": "g", "kind": "finding", "text": "Nobody looked", "explains": ["f"]})
    assert P.debug_map("x", s).startswith("LIKELY CAUSE, NOT PROVEN")
    assert P.debug_map("x", steps(kind="open")).startswith("CAUSE NOT FOUND YET")


def test_a_fix_counts_only_with_a_newer_reading(P, project):
    from probewise import evidence
    assert "FIX (not checked" in P.debug_map("x", steps(), "Use the right pointer")
    assert "newer than P1" in P.debug_map("x", steps(), "Use the right pointer", ["P1: CFSR=0x00008200"])
    (project / "main.c").write_text("int main(void) {}\n")  # the fix removes the line that was cited
    evidence.add("P", "target_status", {}, "CPU is running.")
    out = P.debug_map("x", steps(), "Use the right pointer", ["P2: CPU is running."])
    assert "FIX (checked on the board)" in out and "main.c:3: start();" in out


def test_the_log_survives_a_cut_line_and_stays_small(project):
    from probewise import evidence
    assert evidence.add("P", "a", {}, "one") == "P1"
    f = project / ".probewise/readings.jsonl"
    with f.open("a") as h:
        h.write('{"id": "P2", "te')
    assert evidence.add("P", "a", {}, "two") == "P2" and evidence.get("P2")["text"] == "two"
    for _ in range(900):
        last = evidence.add("P", "a", {}, "x")
    assert last == "P902" and len(evidence._load("P")) <= 2 * evidence.KEEP


def test_drawings_from_an_emulated_deadlock(emulated, project):
    P = emulated("s1.elf", svd=str(__import__("pathlib").Path(__file__).parent / "mini.svd"))
    t, i = P.rtos_report.recorded(), P.irq_report.recorded()
    tid, iid = (re.search(r"\[(P\d+)\]$", x)[1] for x in (t, i))
    out = P.debug_map("Deadlock", [
        {"id": "s", "kind": "symptom", "text": "No samples", "evidence": [f"{tid}: waiting for data in queue g_samples (0/8 full)"]},
        {"id": "c", "kind": "cause", "text": "Opposite lock order", "explains": ["s"], "evidence": [f"{tid}: DEADLOCK", "main.c:53", "main.c:61"]},
        {"id": "o", "kind": "open", "text": "Another bug", "explains": ["s"], "evidence": [f"{iid}: USART6 has priority 0"]}])
    page = (project / ".probewise/reports/root-cause.html").read_text()
    assert "CAUSE FOUND" in out
    assert "held by sensor, so nobody can continue" in page or "held by logger, so nobody can continue" in page
    assert "is stuck at main.c:53" in page and "is stuck at main.c:61" in page
    assert page.index("USART6_IRQHandler") < page.index("FreeRTOS limit:") < page.index("PendSV")


def test_call_chain_with_source(emulated, project):
    P = emulated("s2.elf")
    P.target_control("halt")
    r = P.fault_report.recorded()
    rid = re.search(r"\[(P\d+)\]$", r)[1]
    P.debug_map("Bad pointer", [{"id": "s", "kind": "symptom", "text": "Freeze", "evidence": [f"{rid}: CPU is in BusFault"]},
                                {"id": "c", "kind": "cause", "text": "Constant", "explains": ["s"], "evidence": ["main.c:98"]}])
    page = (project / ".probewise/reports/root-cause.html").read_text()
    assert "Where the code failed" in page and "class=hit><b>93</b>" in page and "class=hit><b>98</b>" in page
