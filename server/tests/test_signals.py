"""Signals: recorded from the board, read from a buffer, and loaded from files."""
import re
from pathlib import Path

import pytest

SVD = str(Path(__file__).parent / "mini.svd")


def i2c(frames, end=(1, 1)):
    """SCL and SDA levels, one microsecond a step, for frames of (byte, acknowledged)."""
    out = [(1, 1)] * 4
    for frame in frames:
        out += [(1, 0), (0, 0)]
        for byte, ack in frame:
            for b in [byte >> i & 1 for i in range(7, -1, -1)] + [0 if ack else 1]:
                out += [(0, b), (0, b), (1, b), (1, b), (0, b)]
        out += [(0, 0), (1, 0), (1, 1), (1, 1)]
    return out + [end] * 5


def uart(data: bytes, bit: float, stop=1):
    t, rows = 1e-3, [(0.0, 1)]
    for b in data:
        for level in [0] + [b >> i & 1 for i in range(8)] + [stop]:
            rows.append((t, level))
            t += bit
        rows.append((t, 1))
        t += 3 * bit
    return rows + [(t + 1e-3, 1)]


def table(path, head, rows):
    path.write_text(head + "\n" + "\n".join(",".join(str(x) for x in r) for r in rows) + "\n")
    return str(path)


@pytest.fixture
def P(project):
    from probewise import probe_server
    return probe_server


def test_recording_shows_what_stops(emulated, project):
    P = emulated("s1.elf", svd=SVD)
    assert "may_halt=true" in P.signal_record(["g_loops"])
    r = P.signal_record.recorded(["g_loops", "holder of g_i2c_lock", "holder of g_log_lock", "running task"], 1.5, True)
    assert re.search(r"g_loops: \d+ changes", r) and "holder of g_i2c_lock: sensor all the time" in r and "holder of g_log_lock: logger all the time" in r
    assert "Anything shorter can be missed" in r and "stops the CPU for each sample" in r
    assert "nobody holds those" in P.signal_record(["holder of g_samples"], 0.2, True)
    assert "Name one value" in P.signal_record(["_SEGGER_RTT"], 0.2, True)
    assert P.target_status() == "CPU is running."
    n = re.search(r"\[(P\d+)\]$", r)[1]
    P.debug_map("x", [{"id": "s", "kind": "symptom", "text": "Stuck", "evidence": [f"{n}: holder of g_log_lock: logger all the time"]}])
    page = (project / ".probewise/reports/root-cause.html").read_text()
    assert "The signals over time" in page and page.count("holder of g_log_lock") >= 3 and ">logger</text>" in page


def test_the_chip_as_its_own_logic_analyzer(emulated, project):
    P = emulated("s0.elf", svd=SVD)
    assert "sample_rate_hz" in P.signal_load("g_port")
    r = P.signal_load.recorded("g_port", 1e6, {"SCL": "bit 6", "SDA": "bit 7"}, "i2c scl=SCL sda=SDA")
    assert "I2C write 0x48, 1 byte: 1A" in r and "at 0.2200 ms: I2C write 0x49, NO ANSWER" in r and "(100 kHz)" in r
    assert "stops changing" not in r  # the bus is idle, which is fine
    a = P.signal_load("g_adc", 10_000, {"TEMP": "every 2", "VBAT": "every 2 from 1"})
    assert "VBAT: 200 samples, lowest 900 at 24.3000 ms, highest 3000" in a
    n = re.search(r"\[(P\d+)\]$", r)[1]
    P.debug_map("x", [{"id": "s", "kind": "symptom", "text": "No answer", "evidence": [f"{n}: at 0.2200 ms: I2C write 0x49, NO ANSWER"]}])
    page = (project / ".probewise/reports/root-cause.html").read_text()
    assert 'class="band"' in page and "Closer look at 1" in page


def test_i2c_errors(P, project):
    rows = lambda x: [(f"{i * 1e-6:.6f}", *v) for i, v in enumerate(x)]
    ok, no = (0x90, True), (0x90, False)
    f = table(project / "a.csv", "Time [s],D0,D1", rows(i2c([[ok, (0x12, True)], [no], [(0x91, True), (0x55, True), (0x66, False)], [ok, (1, False), (2, True)]])))
    r = P.signal_load(f, 0, {"SCL": "D0", "SDA": "D1"}, "i2c scl=SCL sda=SDA")
    assert "write 0x48, 1 byte: 12\n" in r and "write 0x48, NO ANSWER" in r and "byte 1 was REFUSED" in r
    assert "read 0x48, 2 bytes: 55 66\n" in r  # not acknowledging the last byte of a read is normal
    stuck = i2c([[ok]])[:-9] + [(1, 0)] * 40
    r = P.signal_load(table(project / "b.csv", "Time [s],D0,D1", rows(stuck)), 0, {}, "i2c scl=D0 sda=D1")
    assert "SDA stays LOW" in r
    assert "decode needs sda=" in P.signal_load(f, 0, {}, "i2c scl=D0")


def test_uart_speed_and_framing(P, project):
    f = table(project / "u.csv", "Time [s],TX", uart(b"Hello", 1 / 9600))
    assert "0 framing errors: Hello" in P.signal_load(f, 0, {}, "uart rx=TX baud=9600")
    r = P.signal_load(f, 0, {}, "uart rx=TX baud=115200")
    assert "close to 9600" in r and "not 115200" in r
    f = table(project / "v.csv", "Time [s],TX", uart(b"\x10", 1 / 9600, stop=0))
    assert "without a stop bit" in P.signal_load(f, 0, {}, "uart rx=TX baud=9600")


def test_file_formats(P, project):
    (project / "a.vcd").write_text("$timescale 10 us $end\n$scope module libsigrok $end\n$var wire 1 ! D0 $end\n$var wire 1 \" D1 $end\n$upscope $end\n"
                                   "$enddefinitions $end\n#0 1! 0\"\n#1 0! 1\"\n#4 1! 0\"\n#5 1\"\n#300\n")
    r = P.signal_load("a.vcd")
    assert r.startswith("3.0000 ms of 2 signals") and "D0: 2 edges" in r and "low pulse 30 us at 0.0100 ms" in r
    (project / "s.csv").write_text("; CSV generated by libsigrok 0.5.2\n; Channels (2/2): D0, A0\n; Samplerate: 100 kHz\nlogic,V DC\n1,-10\n0,-10\n0,10\n1,10\n")
    r = P.signal_load("s.csv")
    assert "D0: 2 edges" in r and "low pulse 20 us at 0.0100 ms" in r and "A0: 4 samples, lowest -10" in r
    (project / "t.csv").write_text("Time (ms);CH1\n0;1.5\n1;2.5\n2;0.5\n")
    assert "lowest 0.5 at 2.0000 ms" in P.signal_load("t.csv")
    (project / "n.csv").write_text("a,b\n1,0\n0,1\n1,1\n")
    assert "no time column" in P.signal_load("n.csv") and "2 edges" in P.signal_load("n.csv", 1000)
    (project / "x.bin").write_bytes(b"\0\1\2")
    assert "Export the capture as VCD or CSV" in P.signal_load("x.bin")
    assert "neither an array" in P.signal_load("nope.vcd")
    assert "No channel named D9" in P.signal_load("a.vcd", 0, {"X": "D9"})


def test_a_million_edges_stay_small(P, project):
    from probewise import signals, waves
    c = signals.Channel("CLK", "digital", [i * 1e-6 for i in range(1_000_000)], [i & 1 for i in range(1_000_000)])
    cap = signals.Capture([c], 0.0, 1.0, "test")
    d = cap.data()
    assert len(d["channels"][0]["t"]) <= signals.MAX_POINTS and "kept up to" in cap.notes[0]
    assert len(waves.full(d, d["t0"], d["t1"], [])) < 200_000
