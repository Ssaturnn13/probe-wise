---
name: shared-memory-cores
description: Fix or prevent data races and stale data on microcontrollers: volatile, atomics, critical sections, memory barriers, DMA buffers, Cortex-M7 cache coherency, MPU regions, and dual-core chips (STM32H7, WB, MP1, ESP32). Use when data is corrupted, sometimes wrong, or shared between task, interrupt, DMA or another core.
---

# Sharing memory

First say who shares it: task and task, task and interrupt, CPU and DMA, or core and core. Each needs something different.

| Shared between | What works |
|---|---|
| Tasks | Mutex, or a queue so nothing is shared |
| Task and interrupt | Critical section in the task, or a single aligned 32-bit value, or C11 atomics |
| CPU and DMA | Barrier before starting it, and cache handling on Cortex-M7 |
| Two cores | Hardware semaphore (HSEM), plus uncached or maintained memory. Turning interrupts off does nothing to the other core |

- **`volatile` is not enough.** It forces the access but makes nothing atomic. `count++` on a volatile is still read, change, write, and an interrupt fits in between.
- Reads and writes of an aligned 8, 16 or 32-bit value are atomic. 64-bit values, structs and bit-fields are not.
- Cortex-M0/M0+ has no LDREX/STREX, so atomic read-modify-write needs interrupts off there.
- RISC-V has atomic instructions only with the A extension. Without it (ESP32-C3, CH32V003), the compiler calls a library function that turns interrupts off.
- GPIO: use BSRR to set or clear pins. `ODR |=` races with interrupts.
- Save and restore PRIMASK around a critical section instead of blindly enabling interrupts at its end. It may have been called with them already off.

## DMA gives old or wrong data

1. **Can this DMA reach that memory?** On STM32F405/407 the 64 KB CCM RAM at 0x10000000 is not on the bus matrix (RM0090 p.61). On STM32H7 the DTCM at 0x20000000 is out of reach for DMA1 and DMA2. Check the bus matrix figure for your chip, then the buffer's address with `symbol_lookup`.
2. **Cortex-M7 with D-cache on:** clean the cache before the DMA reads memory, invalidate before the CPU reads what the DMA wrote. Buffers must be 32-byte aligned and a multiple of 32 bytes, or the invalidate destroys neighbouring variables. Or put them in an MPU region marked non-cacheable.
3. **Is the buffer still alive?** A buffer on the stack of a function that has returned is a classic.
4. `__DSB()` before enabling the DMA stream, so that writes to the buffer have landed.

How to tell a cache problem: switch the D-cache off (or make the buffer non-cacheable in the MPU) as an experiment. If the fault disappears, it is the cache. Don't judge by comparing with `var_read`: whether the probe sees the cache or the RAM behind it depends on the access port.

## Two cores

ESP32 (two identical cores, one FreeRTOS): share data between tasks with a mutex or queue, and with handlers through `taskENTER_CRITICAL(&spinlock)`. The rest of this section is about chips whose cores differ.

Each core has its own NVIC, SysTick and stack. Find out from the manual which core owns which peripheral clock and RAM. On STM32MP1/MP2, Linux starts the M core through remoteproc, and the resource table in the ELF defines the shared memory: see linux-bringup.

Proof of a race fix: explain the interleaving that failed. "It hasn't happened again" is not proof.
