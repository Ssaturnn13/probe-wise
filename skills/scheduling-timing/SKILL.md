---
name: scheduling-timing
description: Measure and fix timing on a microcontroller: missed deadlines, jitter, high CPU load, slow loops, tick settings, choosing task priorities and periods. Use when something is late or slow, or when asked whether a schedule fits.
---

# Timing and scheduling

Measure first. Guesses about where time goes on a microcontroller are usually wrong.

1. **Is the clock right?** Before any timing question, check `power_report`: a chip still on its internal oscillator, or a wrong `HSE_VALUE`, makes everything slow by the same factor. Compare with what the code assumes (`SystemCoreClock` through `var_read`).
2. **Who uses the CPU?** `cpu_profile`. On Cortex-M3 and larger with a pyOCD probe it samples without stopping the program. Everywhere else it has to stop the CPU briefly. Time asleep or in the idle task is your headroom.
3. **How long does one thing take?** Use the cycle counter around it: enable `DEMCR.TRCENA` and `DWT->CTRL.CYCCNTENA`, subtract two readings of `DWT->CYCCNT` as `uint32_t`. Keep the maximum, not the average. Cortex-M0/M0+ has no cycle counter: use a timer or toggle a pin. RISC-V: `mcycle`, where the core has it. ESP32: `esp_cpu_get_cycle_count()`, one counter per core, so keep the task on one core while measuring.
4. **Who gets in the way?** `irq_report` for interrupts and their priorities, `rtos_report` for tasks.

## Does it fit?

List each periodic task and interrupt with period T and measured worst time C. Load is the sum of C/T.
- Give the shortest period the most urgent priority (rate monotonic), unless there is a reason not to.
- Under about 69% load, that always meets its deadlines, if deadline = period and tasks don't block each other. Above that, work out the response time of each task: R = C + B + the sum over more urgent tasks of ceil(R/Tj)*Cj, repeated until R settles. B is the longest time a less urgent task holds a lock this one needs. It has to stay below the deadline.
- Interrupts count as the most urgent tasks of all.

## Usual causes of jitter

- Critical sections: `taskENTER_CRITICAL` and `irq_lock` delay everything under them. Find the longest.
- Work done in an interrupt that a task could do.
- Flash wait states and cache misses: the first pass through code is slower. Time-critical code can run from RAM.
- Delays that are multiples of the tick. With a 1 ms tick, `vTaskDelay(1)` waits anything from just over 0 to 1 ms.
- Log output through a blocking UART: at 115200 baud each character takes about 87 microseconds.

Report numbers with how they were taken: how many samples, and whether the CPU was stopped for them.
