"""The serial tools, against a real shell on a pseudo-terminal, echo and all."""
import os
import pty
import subprocess

import pytest

from probewise import bench


@pytest.fixture
def shell():
    master, slave = pty.openpty()
    p = subprocess.Popen(["sh", "-i"], stdin=slave, stdout=slave, stderr=slave, start_new_session=True, env={"PS1": "root@stm32mp1:~# ", "PATH": os.environ["PATH"]})
    os.close(slave)
    # pyserial needs a device path, so give it a second terminal joined to the shell's.
    import threading
    m2, s2 = pty.openpty()
    import tty
    tty.setraw(s2)

    def pump(a, b):
        try:
            while d := os.read(a, 4096):
                os.write(b, d)
        except OSError:
            pass
    for a, b in ((master, m2), (m2, master)):
        threading.Thread(target=pump, args=(a, b), daemon=True).start()
    yield os.ttyname(s2)
    p.kill()


def test_output_and_status(shell):
    assert bench.console_run(shell, 115200, "echo hello; echo two", 5) == ("hello\ntwo", 0)


def test_failure_status(shell):
    out, status = bench.console_run(shell, 115200, "ls /nope", 5)
    assert status == 2 and "nope" in out


def test_timeout(shell):
    out, status = bench.console_run(shell, 115200, "sleep 30", 1)
    assert status is None


def test_output_without_newline(shell):
    assert bench.console_run(shell, 115200, "printf abc", 5) == ("abc", 0)
