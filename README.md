# ProbeWise

Gives Claude the two things embedded work depends on: **your board**, through the debug probe you already have, and **your manuals**, searched by page instead of pasted in.

Works with **Arm Cortex-M** (STM32 and others), **RISC-V** microcontrollers, the **ESP32** family, and at a basic level **AVR**.

- Ask "why did it crash?" and it reads the fault registers, the stacked frame and the call chain from the chip.
- Paste an ESP32 "Guru Meditation" dump and it gives the call chain with files and lines, and tells you if your ELF is from another build.
- Ask "why is the sensor task stuck?" and it lists every FreeRTOS or Zephyr task, what each one waits for, and who holds it.
- Ask "where is the real issue?" and it draws the way from the symptom to the cause as a graph. Every step quotes the reading, source line or manual page behind it.
- Ask "what do I write to RCC_CFGR?" and it opens the right page of the reference manual for *your* chip, and compares it with what the register holds now.

It is a Claude Code plugin with four parts: 17 skills, a **probe** server, a **docs** server, and hooks that guard against damage.

## Install

You need [Claude Code](https://code.claude.com) 2.1.281 or later and [uv](https://docs.astral.sh/uv/). uv fetches Python and the libraries by itself.

```
claude plugin marketplace add Ssaturnn13/probe-wise
claude plugin install probewise@probewise
```

Then the probe:

- **ST-Link on Windows**: install ST's USB driver (it comes with STM32CubeIDE and STM32CubeProgrammer).
- **Linux**: install the udev rules from [pyOCD's repository](https://github.com/pyocd/pyOCD/tree/main/udev), then replug the probe.
- **macOS**: nothing for ST-Link and CMSIS-DAP.
- **J-Link**: install SEGGER's J-Link software.

Close STM32CubeIDE's debug session first. Only one program can hold a probe.

## First use

Open Claude Code in your firmware project and say:

> Set up my board. The manuals are in `docs/`.

It finds the probe, identifies the chip, asks whether it is safe to stop the CPU, indexes the PDFs, and writes `.probewise/board.toml`. Get these PDFs from the chip vendor first: **reference manual, datasheet, programming manual, errata sheet, and the board's schematic**. STM32 register files (SVD) are at [modm-io/cmsis-svd-stm32](https://github.com/modm-io/cmsis-svd-stm32).

`.probewise/board.toml` is worth committing. ProbeWise tells git to ignore the rest of that folder: text from your manuals, the log of board readings, and the debug maps.

## Skills

| Skill | For |
|---|---|
| board-setup | Probe, chip, manuals, first connection |
| manual-lookup | Getting an answer out of a 1,700-page manual, for the right chip, with the page |
| schematic-reading | What a pin or net is really wired to |
| show-root-cause | A picture of the diagnosis: symptom, steps, cause, and what was ruled out |
| crash-debug | HardFaults, hangs, resets, memory corruption |
| rtos-tasks | FreeRTOS and Zephyr threads: deadlock, starvation, stacks |
| scheduling-timing | CPU load, deadlines, jitter, priorities |
| interrupts | NVIC, priorities, handlers that never or always fire |
| shared-memory-cores | Races, DMA, caches, two cores |
| clocks-power | Clock trees, sleep modes, current |
| serial-buses | UART, I2C, SPI, CAN |
| driver-from-manual | Writing and reviewing drivers against the manual |
| build-flash-verify | The build, flash and prove-it loop |
| esp32-idf | ESP32 debugger setup, panics, dual-core rules |
| zephyr-project | Devicetree, Kconfig, west |
| yocto-linux | bitbake failures, layers, recipes |
| linux-bringup | Boot chain, device tree, drivers, remoteproc |

## The debug map

`debug_map` writes `.probewise/reports/<name>.html`, one file that opens in any browser without a network. [Example](docs/example-debug-map.html): a planted deadlock on an emulated STM32, found, fixed and checked. The page holds:

- the graph from the symptom down to the cause, with ruled-out suspects to the side
- the call chain with the source around the failing line
- signals as waves over time, inside the steps and in full below the graph, with the moment that matters marked
- which task waits for what, with deadlocks drawn as a ring, and stack use
- Cortex-M interrupts by priority, with the FreeRTOS limit
- the full answers from the board, with the quoted words marked

ProbeWise numbers every answer from the board and the manuals and keeps the last few hundred in `.probewise/`. The map refuses a quote that isn't in the answer it cites, marks steps without evidence as assumed, and calls a fix checked only if you cite a reading taken after the ones that showed the problem. It can't tell whether the reasoning between the steps is right: that is what the quotes are there for.

The log and the pages can hold source code and serial output, passwords typed on a console included. They stay on your computer. Look through a page before you share it.

## Signals without a logic analyzer

| Signal | Needs | Limit |
|---|---|---|
| Variables, pins, registers, the running task, who holds a lock | Only the board and the probe: `signal_record` | Milliseconds. The answer says how far apart the samples really were |
| Fast pins, buses and voltages | Only the board: the firmware stores samples with a timer or the ADC and DMA, and `signal_load` reads the buffer | What the chip's DMA and memory can take. It needs a small temporary change to the firmware |
| Anything else | A logic analyzer or scope, saved as VCD or CSV | |

`signal_load` can also decode I2C and UART and point at missing answers, a stuck bus, framing errors and a wrong baud rate.

## What works on which chip

| | Cortex-M | RISC-V (RV32) | ESP32, S2, S3 (Xtensa) | AVR |
|---|---|---|---|---|
| Variables, registers, breakpoints | Yes | Yes | Yes | Yes |
| Crash explained, with call chain | Yes | Yes | Yes | Call chain only: AVR has no faults |
| Crash decoded from a serial log | Addresses to lines | ESP32-C/H/P: full. Others: addresses to lines | Full | No |
| FreeRTOS tasks and deadlocks | Yes | Yes | Yes, both cores | No |
| Zephyr threads | Yes | Yes | States only, untested | No |
| Interrupts | NVIC, with mistakes flagged | PLIC and ESP-IDF's list. Other controllers through `reg_read` | ESP-IDF's list, both cores | Handlers only |
| Drawn in the debug map | Call chain, tasks, interrupts, signals | Call chain, tasks, signals | Call chain, tasks, signals | Cause graph, signals |
| Recording pins by name | STM32 | Through a register name | Through a register name | Through a register name |
| Reads without stopping the CPU | Yes, through pyOCD | No | No | No |
| Pin and power reports | STM32 | Clock registers only | Clock registers only | No |

64-bit RISC-V and big-endian chips are not supported.

## Probes

| Route | Probes | Reads while the CPU runs | Flashes |
|---|---|---|---|
| `backend = "pyocd"` (default) | ST-Link V2/V3, J-Link, CMSIS-DAP / DAPLink | Yes | Yes, once the chip's pack is installed: `uvx pyocd pack install stm32f407vg` |
| `backend = "gdb"`: needed for RISC-V, ESP32 and AVR | Anything with a GDB server: OpenOCD (Espressif's own for ESP32), ST-LINK_gdbserver, JLinkGDBServer, Black Magic, QEMU | No, it stops the CPU for each read (milliseconds) | No, use the vendor's tool |

## What it won't do to your board

- Writes to flash, option bytes, OTP, ESP32 eFuses and the flash controller are refused by the server itself, whatever Claude is told. Programming goes through `flash_program`, which asks first.
- Commands that lock a chip for ever (RDP level 2, fuses, `espefuse burn`) are blocked in the shell and on the serial console too.
- With `halt_ok = false` in the board profile, nothing that stops the CPU will run.
- Registers that change when read are skipped unless you insist.
- Options: **read-only mode**, and **ask before changing the board** (on by default).

The shell rules match known command lines. They catch mistakes, and are not a security barrier. A script that calls a flashing tool gets past them.

## What has been tested

| Part | Tested on | Not tested |
|---|---|---|
| Manual search | Espressif and GigaDevice headings: only on small made-up PDFs. RM0090 (1,749 pages), STM32F407 datasheet, PM0214, UM1472 | Scanned PDFs have no text to search; pages can still be viewed |
| FreeRTOS, crashes, interrupts | FreeRTOS 11.1 on an emulated STM32F405 | FreeRTOS SMP |
| Zephyr threads | Zephyr 4.5-dev on an emulated Cortex-M3 and RISC-V (by hand, not in the automated tests) | Other versions, Zephyr on ESP32 |
| RISC-V | FreeRTOS 11.1 and a bare program on QEMU's RV32 board | **Any real chip.** GD32V, CH32V, RP2350. Vendor interrupt controllers |
| ESP32 family | ESP-IDF 6.1 on Espressif's emulator: ESP32 (two cores) and ESP32-C3 | **Any real chip**, and Espressif's OpenOCD. S2 and S3 use register numbers taken from Espressif's GDB. C6, H2 and P4 |
| AVR | ATmega328P in QEMU | Any real chip, watchpoints |
| ST-Link / pyOCD route | pyOCD's own code on a simulated probe | **A real probe.** Flashing, J-Link, watchpoints on hardware |
| OpenOCD and other GDB servers | QEMU's GDB server | The others |
| Yocto error finder | bitbake 2.18 with real failing recipes | A full image build |
| Linux console | A shell on a pseudo-terminal | A real board |
| Debug map | Planted deadlock, bus fault and interrupt mistakes on the emulated STM32F405, ESP32 and RISC-V. Pages checked in Chrome, light and dark | Whether Claude picks the right cause on real bugs. Other browsers |
| Signals | Variables, tasks and locks recorded from the emulated STM32F405, RISC-V and ESP32 boards; I2C and ADC samples from a buffer in its memory; files made by sigrok | **The speed through a real ST-Link**, a real timer-and-DMA capture, pins, Zephyr tasks, files from Saleae and scopes (only made-up ones) |
| Clock, power and pin reports | Decoding only: the emulator doesn't model those blocks | Real values |

The skills have not been benchmarked yet. That matters: in one [study of 42 embedded tasks per platform](https://arxiv.org/abs/2603.19583), skills written by a model from memory made results slightly *worse*, while short ones written from observed failures raised ESP-IDF from 31 to 41 of 42. These skills send Claude to the manual and the board instead of stating chip facts, for that reason. See [docs/RESEARCH.md](docs/RESEARCH.md).

## Other agents

Both servers speak plain MCP over stdio, so they work with Codex, Cursor, VS Code and others. The hooks and the skills' automatic loading are specific to Claude Code.

```json
{ "command": "uv", "args": ["run", "--project", "/path/to/probewise/server", "probewise-probe"], "env": { "PROBEWISE_PROJECT": "/path/to/firmware" } }
```

## Develop

```
cd server
FREERTOS_KERNEL=/path/to/FreeRTOS-Kernel uv run pytest
```
The board tests are skipped when their tools are missing:

- Arm: `arm-none-eabi-gcc`, `qemu-system-arm`
- RISC-V: `riscv64-unknown-elf-gcc` with picolibc, `qemu-system-riscv32`
- AVR: `avr-gcc` with avr-libc, `qemu-system-avr`
- ESP32: in an ESP-IDF shell, run `tests/firmware/espidf/build.sh esp32 OUT/esp32` and the same for `esp32c3`. Then set `PROBEWISE_ESP=OUT`, and `QEMU_XTENSA` and `QEMU_ESP_RISCV` to Espressif's emulators

MIT licence. Manuals are not included: they belong to their vendors.
