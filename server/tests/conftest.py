import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
sys.path.insert(0, str(Path(__file__).parents[1] / "src"))


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setenv("PROBEWISE_PROJECT", str(tmp_path))
    monkeypatch.delenv("PROBEWISE_READ_ONLY", raising=False)
    return tmp_path


@pytest.fixture(scope="session")
def firmware(tmp_path_factory):
    """The four test images. Needs an Arm compiler and FREERTOS_KERNEL set to a FreeRTOS-Kernel checkout."""
    kernel = os.environ.get("FREERTOS_KERNEL")
    if not kernel or not shutil.which("arm-none-eabi-gcc") or not shutil.which("qemu-system-arm"):
        pytest.skip("needs arm-none-eabi-gcc, qemu-system-arm and FREERTOS_KERNEL")
    out = tmp_path_factory.mktemp("fw")
    subprocess.run([str(Path(__file__).parent / "firmware/freertos/build.sh"), kernel, str(out)], check=True, capture_output=True)
    return out


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def emulated(project, firmware):
    """Start an emulated STM32F405 on one image and return the probe server module, connected to it."""
    from probewise import probe_server, profile
    procs = []

    def start(image: str, settle: float = 0.8, **extra):
        port = free_port()
        procs.append(subprocess.Popen(["qemu-system-arm", "-M", "olimex-stm32-h405", "-kernel", str(firmware / image), "-display", "none",
                                       "-monitor", "none", "-serial", "null", "-gdb", f"tcp:127.0.0.1:{port}"], stderr=subprocess.DEVNULL))
        time.sleep(settle)
        profile.update({"backend": "gdb", "gdb_address": f"127.0.0.1:{port}", "gdb_server": "qemu", "elf": str(firmware / image), **extra})
        out = probe_server.probe_connect()
        assert "Cortex-M4" in out and "Flash matches" in out, out
        return probe_server
    yield start
    probe_server._drop()
    for p in procs:
        p.kill()
