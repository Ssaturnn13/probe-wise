# What exists, what is missing, and why this is built the way it is

Checked on 28 December 2026.

## The starting assumption is only half true

There is already a lot of embedded tooling for AI agents. The [awesome-hardware-skills](https://github.com/raydeoliveira/awesome-hardware-skills) list alone names dozens of projects. Debug probe access in particular is well covered:

| Project | Does | Compared with the goal here |
|---|---|---|
| [embedded-debugger-mcp](https://github.com/Adancurusul/embedded-debugger-mcp) | probe-rs or OpenOCD, flash, RTT, crash decoding | Its README describes no RTOS view and no manual search |
| [dbgprobe-mcp-server](https://github.com/es617/dbgprobe-mcp-server) | Good symbol and SVD support | J-Link only so far; ST-Link is listed as planned |
| [McuBuddy](https://github.com/sobimask-cpu8086/pyBuddy) | pyOCD, J-Link, SVD, FreeRTOS tasks, Keil | The closest one. Its README describes no manual or schematic search |
| [zephyr-agent-skills](https://github.com/beriberikix/zephyr-agent-skills) | 21 Zephyr skills | Text guidance, no board access |
| [kicad-happy](https://github.com/aklofas/kicad-happy) | Schematic review | For board designers, not firmware |

What I did not find is one tool that joins the two halves: a live register on the board *and* the page that defines it, for the right chip variant. That is what this one is built around. (I read README files, not every repository, so something may have been missed.)

## What the studies say

- **Board feedback matters most.** [Embedded Arena](https://arxiv.org/abs/2606.16190) reports 0% deployment success for frontier models without hardware feedback, and a first success within three iterations with it (from its abstract).
- **Skills written from a model's memory can hurt.** [IoT-SkillsBench](https://arxiv.org/abs/2603.19583), tasks solved out of 42:

  | | No skills | Model-written | Expert-written |
  |---|---|---|---|
  | ESP-IDF | 31 | 27 | 41 |
  | Zephyr | 28 | 27 | 41 |

- **Being told to verify isn't enough.** [Closed-loop evaluation of LLM agents](https://arxiv.org/html/2610.11447v1) found that the workspace has to make checking easy, with visible tests and runtime probes.

## Decisions that follow

1. **Skills hold procedures, not chip facts.** Facts come from the manual or the board, with a page number. The few facts stated were checked where a source was at hand (ST manuals, Zephyr and OpenEmbedded source).
2. **Word search, not embeddings.** Manuals use exact names. What helps is knowing that TIM2_CR1 is written TIMx_CR1, that SCB_CFSR is headed "CFSR", and which chapter is for which chip. It needs no server and no model, and nothing leaves the computer.
3. **The wrong chapter is the main trap.** RM0090 defines RCC_CFGR twice, for different parts. Results are ranked and marked by chip.
4. **pyOCD first.** It drives ST-Link, J-Link and CMSIS-DAP directly and reads memory without stopping the CPU. That matters when the board runs a motor. A GDB route covers the rest.
5. **Kernel structures are read through debug info**, so they follow the kernel version and configuration that were built.
6. **Safety lives in the server.** A prompt can be ignored. A refused write can't.

## Beyond Arm

- **RISC-V and ESP32 come next** because of how many current boards use them. That order is a judgement: I found no survey with usable numbers per architecture.
- **The shared part is large.** Variables, RTOS lists, registers and manuals work the same on all of them. Only traps, interrupts, saved registers and call chains are separate, in `arch.py`.
- **Each architecture gets its best source for a call chain**: the compiler's unwind tables on RISC-V, the register windows on Xtensa, and checked return addresses on Cortex-M and AVR.
- **ESP32 users mostly have a serial log, not a debugger**, so a crash can be decoded from the log alone.
- **A GDB server is the only route** for these chips, since pyOCD drives Arm only. It stops the CPU for each read.

## Not done

- Reading RISC-V memory without stopping the CPU. OpenOCD can do it on chips with system bus access, but not through GDB's protocol.
- 64-bit RISC-V, PIC, MSP430, Renesas RX and TriCore.

- A benchmark with and without the skills. It is the only way to know that they help.
- ThreadX: detected, with instructions for walking it by hand.
- Cortex-A through the probe. Linux boards are reached by serial console or SSH.
