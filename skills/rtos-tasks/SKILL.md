---
name: rtos-tasks
description: Inspect and fix FreeRTOS or Zephyr tasks and threads: deadlocks, stuck or starved tasks, stack overflow, mutex and queue problems, priority inversion. Use when a task does not run, the system freezes without a fault, or when creating tasks and choosing stack sizes.
---

# Tasks and threads

Start with `rtos_report`. It shows each task's state, what it waits for, who holds that, the stack never used, and the call chain. It flags deadlock, inversion, starvation and low stacks. Take two snapshots a second apart: what doesn't change is stuck. The show-root-cause skill draws who waits for whom.

| You see | It means |
|---|---|
| A waits for a lock B holds, B waits for one A holds | Deadlock. Fix the order: every task takes the locks in the same order |
| A waits for a mutex and the holder is sleeping | The holder blocks while holding a lock. Shorten the locked part |
| Ready but never RUNNING | Starved by an equal or more urgent task that never blocks: `cpu_profile` shows which |
| Everything blocked, idle running | Nothing is broken in the kernel. The event never came: look at the interrupt or peripheral that should send it |
| Scheduler suspended | A vTaskSuspendAll without its xTaskResumeAll |
| No tasks yet | The scheduler never started: creation failed (heap) or it crashed before |

## Easy to get wrong

- **Priority direction.** FreeRTOS: higher number = more urgent. Zephyr: lower = more urgent, and negative means cooperative. NVIC: lower = more urgent; a RISC-V PLIC and the ESP32: higher. Several of these in one bug report is normal.
- **Stack units.** `xTaskCreate` takes words (4 bytes on 32-bit chips), but **bytes** on ESP-IDF. Zephyr stack sizes are bytes.
- **A binary semaphore is not a mutex.** It has no owner and no priority inheritance. Protect shared data with a mutex; signal events with a semaphore or a task notification.
- **Mutexes can't be used in interrupts**, in either kernel.
- **`vTaskDelay(n)` drifts** by the loop's own run time. For a fixed period use `vTaskDelayUntil` / `xTaskDelayUntil`.
- A printf with floats can use over a kilobyte of stack on its own.

## Sizing a stack

Run the worst case (deepest call, longest log line, every error path), then read "stack never used". Leave a margin for an interrupt landing at the deepest point: a Cortex-M saves 32 bytes, or 104 with floating-point state. RISC-V and Xtensa ports save all registers, well over 100 bytes. Turn on `configCHECK_FOR_STACK_OVERFLOW 2` or Zephyr's `CONFIG_HW_STACK_PROTECTION` during development.

## What the report needs from the build

- Both: debug info (`-g`), including for the kernel itself.
- FreeRTOS: `configRECORD_STACK_HIGH_ADDRESS 1` to see total stack sizes.
- Zephyr: `CONFIG_THREAD_MONITOR`, `CONFIG_THREAD_NAME`, `CONFIG_THREAD_STACK_INFO` and `CONFIG_INIT_STACKS`, all `=y`.
