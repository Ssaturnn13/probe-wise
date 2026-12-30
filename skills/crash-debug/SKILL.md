---
name: crash-debug
description: Diagnose a crash or hang on a microcontroller: HardFault, BusFault, a RISC-V trap, an ESP32 panic, a stuck board, an assert, a watchdog reset or a random reboot. Use before changing any code, and before resetting the board.
---

# Find out why it crashed

**Don't reset first.** The evidence is in the registers and RAM, and a reset destroys it.

1. `target_status`. If it still runs, decide with the user whether stopping it is safe, then `target_control("halt")`.
2. `fault_report`. It decodes the fault bits, the stacked registers and the call chain.
3. Check the report's warnings about the ELF. If flash doesn't match the ELF, the line numbers are fiction.
4. Read the failing line, and the variables it used, with `var_read`. The stacked r0-r3 are the function's arguments if it failed near its start.
5. State the cause as: *this instruction* touched *this address* because *this variable* held *this value*, set *there*. If you can't fill in the last part, keep looking.

**Only a serial log?** `crash_log_decode` turns the addresses in it into functions and lines, without a debugger.

Cortex-M:

| Evidence | Meaning |
|---|---|
| PRECISERR + BFAR valid | The stacked PC is the culprit |
| IMPRECISERR | The PC is *after* the culprit. On Cortex-M3/M4, set ACTLR.DISDEFWBUF early in startup and reproduce; it becomes precise |
| BFAR in peripheral space | That peripheral's clock is off: `reg_read` its RCC enable bit |
| INVSTATE, PC near 0 | Call through a NULL or corrupted function pointer |
| STKERR or MSTKERR | Stack overflow: `rtos_report` for tasks, `_estack` and the linker script for MSP |
| NOCP | FPU instruction before CPACR was set |
| In the default handler, no fault bits | An enabled interrupt has no handler, often a misspelled name: `irq_report` |
| Address close to 0 | NULL pointer plus a member offset. The offset tells you which member |

RISC-V: `mepc` is the instruction, `mcause` the reason, `mtval` the address (some cores leave it at 0).

| mcause | Meaning |
|---|---|
| 1 | Jumped to an address without code: a bad function pointer or return address |
| 2 | Illegal instruction: the PC is in data, or the code was built for an extension this core lacks. Compare `-march` with the manual |
| 4, 6 | Misaligned access. Many small cores don't allow it, though Cortex-M4 code got away with it |
| 5, 7 | Nothing answers at `mtval`, or memory protection forbids it |

These registers keep the last trap. An interrupt overwrites them, so halt before anything else runs.

ESP32: see the esp32-idf skill. AVR has no faults: a restart without a reset cause in MCUSR is usually an interrupt with no `ISR()`.

**Corruption** (a value is wrong but nothing nearby writes it): `breakpoint("the_variable", watch_bytes=4)`, resume, and poll `target_status`. It stops at the writer.

**Resets without a fault**: read the reset flags (RCC_CSR on most STM32) before anything clears them. Watchdog, brown-out and software resets each have their own bit.

**Not a fault, just stuck**: halt two or three times and compare where it is, or use `cpu_profile`. A loop on a status flag means that flag never came: check that peripheral.

After the fix, reproduce the original trigger on the board and show that `fault_report` stays clean.

To show the user the way from the symptom to the cause, draw it: see the show-root-cause skill.
