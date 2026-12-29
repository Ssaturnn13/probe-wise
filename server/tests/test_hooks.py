import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

HOOKS = Path(__file__).parents[2] / "hooks"
T = "mcp__plugin_probewise_probe__"


def run(tool, args, project, **env):
    r = subprocess.run([sys.executable, str(HOOKS / "guard.py")], input=json.dumps({"tool_name": tool, "tool_input": args}), text=True, capture_output=True,
                       env={**os.environ, "CLAUDE_PROJECT_DIR": str(project), **env}, check=True)
    return json.loads(r.stdout)["hookSpecificOutput"]["permissionDecision"] if r.stdout else None


@pytest.mark.parametrize("cmd,want", [
    ("STM32_Programmer_CLI -c port=SWD -ob rdp=0xCC", "deny"),
    ("STM32_Programmer_CLI -c port=SWD -ob RDP=0xBB", "ask"),
    ("STM32_Programmer_CLI -c port=SWD -w build/app.elf -v -rst", "ask"),
    ("STM32_Programmer_CLI -c port=SWD \\\n -e all", "ask"),
    ("STM32_Programmer_CLI -l", None),
    ("openocd -f board.cfg -c 'program app.elf verify reset exit'", "ask"),
    ("openocd -f interface/stlink.cfg -f target/stm32f4x.cfg", None),
    ("west build -b nucleo_f401re", None), ("west flash", "ask"),
    ("st-flash read out.bin 0x08000000 0x1000", None), ("st-flash --reset write a.bin 0x08000000", "ask"),
    ("sudo dd if=image.wic of=/dev/sdb bs=4M", "ask"), ("dd if=a of=b.bin", None),
    ("idf.py build", None), ("idf.py -p /dev/ttyUSB0 flash monitor", "ask"), ("idf.py erase-flash", "ask"), ("idf.py size", None),
    ("esptool.py --chip esp32 write_flash 0x0 a.bin", "ask"), ("esptool --chip esp32s3 write-flash 0x0 a.bin", "ask"), ("esptool flash-id", None),
    ("espefuse.py --port COM4 burn_efuse JTAG_DISABLE", "deny"), ("espefuse burn-key BLOCK_KEY0 k.bin XTS_AES_128_KEY", "deny"),
    ("espefuse.py summary", None), ("picotool otp set 0x40 1", "deny"), ("picotool info", None), ("picotool load a.uf2", "ask"),
    ("avrdude -c usbasp -p m328p -U flash:w:a.hex:i", "ask"), ("avrdude -c usbasp -p m328p -U lfuse:w:0xff:m", "ask"),
    ("avrdude -c usbasp -p m328p -U flash:r:a.hex:i", None), ("wlink flash fw.bin", "ask"), ("wlink status", None),
    ("pio run -t upload", "ask"), ("pio run", None), ("openocd -f board/esp32s3-builtin.cfg", None),
    ("openocd -f board/esp32-bridge.cfg -c 'program_esp a.bin 0x10000 verify exit'", "ask"),
    ("bitbake core-image-minimal", None), ("make -j8", None), ("make flash", "ask"), ("ls flash/", None),
])
def test_shell_commands(cmd, want, tmp_path):
    assert run("Bash", {"command": cmd}, tmp_path) == want


def test_board_tools(tmp_path):
    assert run(T + "reg_read", {"name": "RCC"}, tmp_path) is None
    assert run(T + "mem_write", {"address": "0x20000000"}, tmp_path) == "ask"
    assert run(T + "mem_write", {}, tmp_path, CLAUDE_PLUGIN_OPTION_CONFIRM_WRITES="false") is None
    assert run(T + "flash_program", {}, tmp_path, CLAUDE_PLUGIN_OPTION_CONFIRM_WRITES="false") == "ask"
    assert run(T + "serial_exchange", {"seconds": 2}, tmp_path) is None
    assert run(T + "serial_exchange", {"send": "fuse prog 0 1 1\n"}, tmp_path) == "deny"
    assert run(T + "linux_console_run", {"command": "fw_setenv a b"}, tmp_path, CLAUDE_PLUGIN_OPTION_CONFIRM_WRITES="false") == "ask"
    assert run(T + "target_control", {"action": "halt"}, tmp_path) == "ask"
    assert run(T + "target_control", {"action": "resume"}, tmp_path) is None
    (tmp_path / ".probewise").mkdir()
    (tmp_path / ".probewise/board.toml").write_text("halt_ok = true\n")
    assert run(T + "target_control", {"action": "halt"}, tmp_path) is None


def start(project):
    r = subprocess.run([sys.executable, str(HOOKS / "session_start.py")], input="{}", text=True, capture_output=True,
                       env={**os.environ, "CLAUDE_PROJECT_DIR": str(project)}, check=True)
    return r.stdout


def test_session_start(tmp_path):
    assert start(tmp_path) == ""  # silent in projects that aren't embedded
    (tmp_path / "prj.conf").write_text("")
    assert "board-setup" in start(tmp_path)
    (tmp_path / ".probewise").mkdir()
    (tmp_path / ".probewise/board.toml").write_text('chip = "STM32F407VG"\n')
    assert "chip=STM32F407VG" in start(tmp_path)
