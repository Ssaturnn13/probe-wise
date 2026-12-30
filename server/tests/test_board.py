"""The probe tools against real FreeRTOS firmware on an emulated STM32F405."""
import time
from pathlib import Path

SVD = str(Path(__file__).parent / "mini.svd")


def test_deadlock_and_interrupt_mistakes(emulated):
    P = emulated("s1.elf", svd=SVD)
    r = P.rtos_report()
    assert "DEADLOCK" in r and "g_i2c_lock, held by sensor" in r and "g_log_lock, held by logger" in r
    assert "waiting for data in queue g_samples (0/8 full)" in r
    assert "xQueueReceive" in r and "consumer_task" in r
    r = P.irq_report()
    assert "EXTI0 is enabled but its vector is the default handler" in r
    assert "USART6 has priority 0, above the FreeRTOS ceiling of 5" in r and "xQueueGenericSendFromISR" in r


def test_healthy_firmware_raises_no_alarm(emulated):
    P = emulated("s0.elf", svd=SVD)
    assert "Problems" not in P.rtos_report()
    assert P.rtt_read().startswith("beat\n")
    assert P.target_status() == "CPU is running."  # reading left it running


def test_crash_is_traced_to_its_line(emulated):
    P = emulated("s2.elf", svd=SVD)
    assert "is running" in P.fault_report()
    P.target_control("halt")
    r = P.fault_report()
    assert "PRECISERR" in r and "BFAR=0xc0000002" in r and "PSP stack" in r
    assert "average" in r and "main.c:" in r and "fault_task" in r


def test_starvation_and_profile(emulated):
    P = emulated("s3.elf")
    assert "beat is ready but hog (prio 5) is running" in P.rtos_report()
    assert "may_halt=true" in P.cpu_profile(20, 1)
    assert "crunch" in P.cpu_profile(40, 3, True).split("\n")[1]


def test_variables_breakpoints_and_registers(emulated):
    P = emulated("s2.elf", svd=SVD)
    assert "celsius = -12" in P.var_read("g_sensor[0]") and '"motor"' in P.var_read("g_sensor[1].label")
    assert "past the end" in P.var_read("g_sensor[7]") and "no member" in P.var_read("g_sensor[0].nope")
    P = emulated("s0.elf", svd=SVD)
    P.breakpoint("beat_task")
    P.breakpoint("g_loops", watch_bytes=4)
    time.sleep(0.3)
    assert "halted at beat_task" in P.target_status()
    assert "DIV = 0x2d9" in P.reg_read("USART1.BRR")
    assert "Not read" in P.reg_read("USART1.DR") and "skipped" in P.reg_read("USART1")


def test_dangerous_writes_are_refused(emulated, monkeypatch):
    P = emulated("s0.elf", svd=SVD)
    for a in ("0x08000000", "0x1FFFC000", "0x40023C14", "0x40023C08"):
        assert "refused" in P.mem_write(a, "0"), a
    assert "refused" in P.mem_write("0x1FFFFFFC", "0")
    assert "Wrote" in P.mem_write("0x20010000", "7")
    monkeypatch.setenv("PROBEWISE_READ_ONLY", "true")
    assert "read-only" in P.mem_write("0x20010000", "7") and "read-only" in P.target_control("reset") and "read-only" in P.flash_program()


def test_halt_ok_false_is_enforced(emulated):
    P = emulated("s0.elf")
    P.profile.update({"halt_ok": "false"})
    for call in (lambda: P.target_control("halt"), lambda: P.breakpoint("main"), lambda: P.rtos_report(), lambda: P.mem_read("0x20000000")):
        assert "halt_ok = false" in call()
    assert "halt_ok = false" in P.probe_connect()


def test_wrong_elf_is_noticed(emulated, firmware):
    P = emulated("s0.elf")
    P.profile.update({"elf": str(firmware / "s1.elf")})
    assert "does not match" in P.probe_connect()


def test_lost_connection_is_reported(emulated):
    P = emulated("s0.elf")
    P._target.rsp.sock.shutdown(2)  # what a killed GDB server looks like
    assert "Error" in P.mem_read("0x20000000")
    assert "Not connected" in P.mem_read("0x20000000")


def test_pyocd_path_reads_without_stopping_the_cpu(emulated, firmware):
    """pyOCD's real code on a simulated ST-Link: the default route for real probes."""
    from pyocd.core.session import Session

    from probewise import backends
    from fake_probe import FakeProbe
    P = emulated("s1.elf", svd=SVD)
    fp = FakeProbe(P._target)
    P._target = backends.PyocdTarget(session=Session(fp, options={"target_override": "cortex_m", "connect_mode": "attach", "resume_on_disconnect": True}))
    assert "DEADLOCK" in P.rtos_report()
    assert "USART6 has priority 0" in P.irq_report()
    assert "DIV = 0x2d9" in P.reg_read("USART1.BRR")
    r = P.signal_record(["g_loops", "holder of g_i2c_lock", "USART1.BRR"], 0.5)
    assert "holder of g_i2c_lock: sensor all the time" in r and "USART1.BRR: 729 all the time" in r and "stops the CPU" not in r
    assert fp.halts == 0
    P.profile.update({"halt_ok": "false"})
    assert "DEADLOCK" in P.rtos_report()  # allowed here, because nothing stops
    P.profile.update({"halt_ok": "true"})
    assert "halted" in P.target_control("halt") and fp.halts == 1
    assert "nothing would change" in P.signal_record(["g_loops"], 0.5)
    assert "PC is" in P.core_registers()
    assert "running" in P.target_control("resume")
    assert "pack" in P.flash_program()
