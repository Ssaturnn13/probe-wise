"""RISC-V, Xtensa (ESP32) and AVR, on emulated boards.

FreeRTOS on a bare RISC-V core and the AVR need compilers from most Linux distributions. The ESP32 images take ESP-IDF: build them
with firmware/espidf/build.sh and set PROBEWISE_ESP to the folder that holds esp32/ and esp32c3/.
"""
import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from conftest import free_port

HERE = Path(__file__).parent / "firmware"


@pytest.fixture(scope="session")
def images(tmp_path_factory):
    out = tmp_path_factory.mktemp("arch")
    kernel = os.environ.get("FREERTOS_KERNEL")
    if kernel and shutil.which("riscv64-unknown-elf-gcc"):
        subprocess.run([str(HERE / "riscv/build.sh"), kernel, str(out / "riscv")], check=True, capture_output=True)
    if shutil.which("avr-gcc"):
        subprocess.run([str(HERE / "avr/build.sh"), str(out / "avr")], check=True, capture_output=True)
    return out


@pytest.fixture
def board(project, images):
    from probewise import probe_server, profile
    procs = []

    def start(kind: str, image: str, **extra):
        esp = Path(os.environ.get("PROBEWISE_ESP", "/nonexistent"))
        folder = esp / kind if kind.startswith("esp") else images / kind
        elf, log = folder / f"{image}.elf", project / "serial.txt"
        port, wait = free_port(), 1.0
        if kind == "riscv":
            cmd = ["qemu-system-riscv32", "-M", "virt", "-bios", "none", "-kernel", str(elf), "-serial", "null"]
        elif kind == "avr":
            cmd = ["qemu-system-avr", "-M", "uno", "-bios", str(elf), "-serial", "null"]
        else:
            cmd = [os.environ.get("QEMU_XTENSA", "qemu-system-xtensa"), "-M", "esp32", "-smp", "2"] if kind == "esp32" else \
                  [os.environ.get("QEMU_ESP_RISCV", "qemu-system-riscv32"), "-M", "esp32c3"]
            cmd += ["-drive", f"file={folder / image}.bin,if=mtd,format=raw,snapshot=on", "-serial", f"file:{log}"]
            extra.setdefault("chip", {"esp32": "ESP32", "esp32c3": "ESP32-C3"}[kind])
            wait = 5.0
        if not elf.exists() or not shutil.which(cmd[0]):
            pytest.skip(f"needs {elf.name} for {kind} and {cmd[0]}")
        procs.append(subprocess.Popen(cmd + ["-display", "none", "-monitor", "none", "-gdb", f"tcp:127.0.0.1:{port}"],
                                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
        time.sleep(wait)
        profile.update({"backend": "gdb", "gdb_address": f"127.0.0.1:{port}", "gdb_server": "qemu", "elf": str(elf), **extra})
        out = probe_server.probe_connect()
        assert "matches" in out and "WARNING" not in out, out
        probe_server.log = log
        return probe_server
    yield start
    probe_server._drop()
    for p in procs:
        p.kill()


@pytest.mark.parametrize("kind", ["riscv", "esp32", "esp32c3"])
def test_deadlock_is_found(board, kind):
    P = board(kind, "s1")
    r = P.rtos_report()
    assert "DEADLOCK" in r and "g_i2c_lock, held by sensor" in r and "g_log_lock, held by logger" in r
    for task in ("sensor", "logger"):  # each chain leads from the kernel to the task, and ends there
        at = next(b for a, b in zip(r.split("\n"), r.split("\n")[1:]) if a.startswith(f"  {task}:"))
        assert "xQueueSemaphoreTake" in at and f"{task}_task" in at, at
        assert at.rstrip().endswith(")") and at.count("_task") == 1, at
    assert P.target_status() == "CPU is running."
    s = P.signal_record(["g_loops", "holder of g_i2c_lock", "running task"], 0.6, True)
    assert "holder of g_i2c_lock: sensor all the time" in s and "changes, from" in s and "running task: " in s and "running task: 0x" not in s, s
    n = P.rtos_report.recorded().rsplit("[", 1)[1][:-1]
    P.debug_map("Deadlock", [{"id": "s", "kind": "symptom", "text": "Stuck", "evidence": [f"{n}: DEADLOCK"]}])
    page = (P.profile.bench_dir() / "reports/root-cause.html").read_text()
    assert "so nobody can continue" in page and "is stuck at main.c:" in page


@pytest.mark.parametrize("kind", ["riscv", "esp32", "esp32c3"])
def test_healthy_firmware_raises_no_alarm(board, kind):
    P = board(kind, "s0")
    assert "DEADLOCK" not in (r := P.rtos_report()) and "stack" not in r.partition("Problems")[2], r
    P.target_control("halt")
    assert "no crash" in P.fault_report()
    assert "beat_task" in P.breakpoint("beat_task")
    P.breakpoint("g_loops", watch_bytes=4)
    P.target_control("resume")
    time.sleep(0.5)
    assert "halted at" in P.target_status() and "beat_task" in P.fault_report()


@pytest.mark.parametrize("kind,why", [("riscv", "mtval=0xc0000002"), ("esp32", "LoadProhibited"), ("esp32c3", "mtval=0x00000002")])
def test_crash_is_traced_to_its_line(board, kind, why):
    P = board(kind, "s2")
    P.target_control("halt")
    r = P.fault_report()
    assert why in r and "average" in r and "fault_task" in r and "main.c:" in r, r
    assert "pc=0x" in P.core_registers()


def test_crash_without_a_kernel(board):
    P = board("riscv", "s4")
    P.target_control("halt")
    r = P.fault_report()
    assert "mcause=0x5" in r and r.index("trap_handler") < r.index("main+"), r
    main = P._elf().symbols["main"][0]
    assert f"{main:#010x} main" in P.crash_log_decode(f"FATAL\n  pc: {main:08x} status: 00001880\n")
    assert "Wrote" not in P.mem_write("0x20000000", "1", 3) and "refused" in P.mem_write("0x08000000", "1")


@pytest.mark.parametrize("kind", ["riscv", "esp32", "esp32c3"])
def test_starvation_and_profile(board, kind):
    P = board(kind, "s3")
    r = P.rtos_report()
    assert "beat is ready but hog (prio 5) is running" in r
    assert ("on core 1, the only one it may use" in r) == (kind == "esp32")
    assert "crunch" in P.cpu_profile(30, 3, True)


def test_interrupt_lists(board):
    assert "source 10: priority 3, enabled" in board("riscv", "s0").irq_report()


def test_esp_interrupt_list(board):
    r = board("esp32", "s0").irq_report()
    assert "core 1 int 1 level 1: FROM_CPU1" in r and "timer 0" in r


@pytest.mark.parametrize("kind", ["esp32", "esp32c3"])
def test_panic_on_the_serial_port(board, kind):
    P = board(kind, "s2")
    P._drop()  # the log alone has to be enough
    r = P.crash_log_decode(log_file=str(P.log))
    assert "is the image that crashed" in r and "read_celsius" in r and r.index("average") < r.index("fault_task") and "main.c:" in r, r
    P.profile.update({"elf": P.profile.load()["elf"].replace("s2.elf", "s1.elf")})
    assert "NOT the image that crashed" in P.crash_log_decode(P.log.read_text(errors="replace"))


def test_fuses_and_flash_are_refused(board):
    P = board("esp32", "s0")
    assert "burnt fuse" in P.mem_write("0x3FF5A004", "1") and "flash" in P.mem_write("0x400D0020", "0")
    assert "idf.py flash" in P.flash_program()
    assert "Wrote" in P.mem_write("g_loops", "7")


def test_avr(board):
    P = board("avr", "avr")
    assert "celsius = -12" in P.var_read("g_sensor[0]") and '"motor"' in P.var_read("g_hot->label")
    assert " = 0" not in P.var_read("g_ticks")
    assert "g_ticks: " in P.signal_record(["g_ticks"], 0.4, True) and "all the time" not in P.signal_record(["g_ticks"], 0.4, True)
    P.target_control("halt")
    r = P.fault_report()
    assert "no fault exceptions" in r and "main+" in r, r
    assert "vector 11 -> __vector_11" in P.irq_report()
    P.breakpoint("__vector_11")
    P.target_control("resume")
    time.sleep(0.3)
    assert "halted at __vector_11" in P.target_status()
    assert "avrdude" in P.mem_write("0x100", "0", 1) and "avrdude" in P.mem_write("0x820000", "0", 1)


def test_pyocd_is_refused_for_other_architectures(project):
    from probewise import probe_server, profile
    profile.update({"chip": "ESP32-S3"})
    assert "backend = gdb" in probe_server.probe_connect()


def test_calls_are_decoded():
    """Encodings checked against objdump's output for the same bytes."""
    from probewise import insn
    code = lambda blob, base: lambda a, n: blob[a - base:a - base + n] if base <= a and a + n <= base + len(blob) else None
    # riscv: jal ra,+0x10 at 0x100; c.jal +4 at 0x104; auipc ra,0x1 + jalr ra,8(ra) at 0x106
    rv = bytes.fromhex("ef000001" "1120" "97100000" "e7808000")
    assert list(insn.calls("riscv", rv, 0x100)) == [0x110, 0x108, 0x110E]
    assert insn.call_before("riscv", code(rv, 0x100), 0x104) == (True, 0x110)
    assert insn.call_before("riscv", code(rv, 0x100), 0x10E) == (True, 0x110E)
    assert not insn.call_before("riscv", code(b"\x13\0\0\0" * 2, 0x100), 0x104)[0]
