---
name: interrupts
description: Work with interrupts on Cortex-M, RISC-V and ESP32: an interrupt that never fires, fires forever or crashes, NVIC priorities, FromISR rules, EXTI, latency, and writing handlers. Use when adding an interrupt or when one misbehaves.
---

# Interrupts

`irq_report` first. It lists what is enabled, pending and active, with priority and handler. On Cortex-M it also flags handlers that are missing or too urgent for FreeRTOS. The show-root-cause skill draws them by priority.

The steps below use Cortex-M names. The same path on other chips: peripheral flag and enable bit, interrupt controller, CPU enable, handler.

| | Controller | More urgent is | CPU-wide switch |
|---|---|---|---|
| Cortex-M | NVIC | the **lower** number | PRIMASK, BASEPRI |
| RISC-V with a PLIC | PLIC: priority above the threshold, and `mie` bit 11 | the **higher** number; 0 is never | `mstatus.MIE` |
| Other RISC-V | The vendor's own (CLIC, ECLIC, PFIC). Read its chapter first | look it up | `mstatus.MIE` |
| ESP32 family | Interrupt matrix, through `esp_intr_alloc` | the **higher** level | the level in PS (Xtensa), `mstatus.MIE` (RISC-V) |
| AVR | none | the lower vector, and they don't nest | the I bit in SREG |

A PLIC source must be claimed and then completed. A handler that skips the completion never sees that source again.

## It never fires. Follow the signal in order

1. Peripheral: is the event flag set, and its interrupt-enable bit? `reg_read` the control register. Status registers may be skipped because reading clears flags.
2. EXTI lines only: right port selected in SYSCFG (and SYSCFG's clock on), edge selected, mask set.
3. NVIC: enabled? Pending but not running means something masks it: `core_registers` shows PRIMASK and BASEPRI, or a more urgent handler is still active.
4. Vector: does it point at your function? The name must match the startup file exactly. A typo leaves the weak default in place, with no warning. In C++ it also needs `extern "C"`.
5. Does VTOR point at this image's table? Bootloaders get this wrong.

## It fires forever, or again right after returning

The flag wasn't cleared, or was cleared too late. A write to a peripheral can still be on its way when the handler returns: clear the flag at the start, or read the register back before leaving. Look up *how* it clears, with `doc_register`: write 1, write 0, or a read sequence.

With write-1-to-clear flags, `REG |= FLAG` clears **every** flag that was set. Write only the one bit: `REG = FLAG`.

## Priorities

- Lower number = more urgent. Only the top bits exist (4 on most STM32), so in the raw register level 5 is 0x50. `NVIC_SetPriority` takes 5; `configMAX_SYSCALL_INTERRUPT_PRIORITY` takes the shifted value.
- FreeRTOS: a handler that calls any `...FromISR` function must have a number **equal to or larger** than the ceiling. The reset priority is 0, which is too urgent. So an interrupt enabled without setting a priority is a bug that shows up as rare list corruption.
- Handlers above the ceiling are never delayed by the kernel, and may not call it at all.
- FreeRTOS needs all priority bits as preemption bits: `NVIC_SetPriorityGrouping(0)`, or `NVIC_PRIORITYGROUP_4` in ST's HAL.
- Zephyr: use `IRQ_CONNECT` or `irq_connect_dynamic`. Don't touch the NVIC directly.

## In a handler

Do: read the data, clear the flag, wake a task, leave. Use the `FromISR` forms, and pass the woken flag to `portYIELD_FROM_ISR`; otherwise the task waits for the next tick.
Don't: block, take a mutex, allocate, printf, or wait on a flag.
Variables shared with a handler: see the shared-memory-cores skill.
