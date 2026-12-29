---
name: esp32-idf
description: Work on ESP32 chips with ESP-IDF: connect the debugger, read Guru Meditation panics and backtraces, watchdog and cache errors, dual-core tasks, interrupts and IRAM. Use for any ESP32, S2, S3, C, H or P series project, also with Arduino or PlatformIO.
---

# ESP32 and ESP-IDF

Two CPU families share the name. **ESP32, S2 and S3 are Xtensa. The C, H and P series are RISC-V.** Registers, crash causes and the manual's CPU chapter differ, so set `chip` in the board profile (`ESP32-S3`, not `ESP32`).

## A crash: start with the serial log

1. Get the whole dump, from `Guru Meditation Error` to `ELF file SHA256`: `serial_exchange`, or ask the user to paste it.
2. `crash_log_decode`. It checks that `elf` is the build that crashed and gives the call chain with lines. No debugger needed. The ELF is `build/<project>.elf`, not the `.bin`.
3. If it says the ELF is a different build, stop there and find the right one.

| Panic | Look for |
|---|---|
| LoadProhibited, StoreProhibited, Load/Store access fault | The address. Near 0 is a NULL pointer; the offset names the member |
| Interrupt wdt timeout | Interrupts were off too long: a long handler or critical section on the core named |
| Task watchdog got triggered | A task that never blocks starves the idle task on that core: `rtos_report`, `cpu_profile` |
| Cache disabled but cached memory region accessed | A handler registered with `ESP_INTR_FLAG_IRAM` touched flash. All it calls needs `IRAM_ATTR`, its constants `DRAM_ATTR` |
| Stack canary watchpoint, stack protection fault | The task named overflowed: `rtos_report` shows its unused stack |
| Brownout | Power, not code: the supply, the cable, or a radio burst |

## Connecting the debugger

Reads go through Espressif's own OpenOCD (pyOCD only drives Arm chips). Start it in the background and leave it running:

```
openocd -c 'set ESP_RTOS hwthread' -f board/esp32s3-builtin.cfg
```

- `hwthread` makes both cores visible. Without it OpenOCD shows tasks instead, and only one core's registers can be read.
- `-builtin.cfg` files exist for S3 and the C, H and P series: a USB cable to the chip's own USB pins is enough. C2, the original ESP32 and S2 need an external adapter: `board/esp32-bridge.cfg` or the config for the adapter.
- Profile: `backend = gdb`, `gdb_server = openocd`, `gdb_address = 127.0.0.1:3333`. SVD files: https://github.com/espressif/svd
- Every read stops the CPU for a moment, which can drop Wi-Fi and Bluetooth connections. Prefer the serial log when it is enough.
- With a debugger attached, a panic doesn't print registers. The firmware stops at the faulting instruction: call `fault_report`.
- `CONFIG_FREERTOS_WATCHPOINT_END_OF_STACK` takes one of the chip's few watchpoints.

## Different from ordinary FreeRTOS

- `xTaskCreate` takes the stack size in **bytes**, not words.
- Critical sections need a spinlock: `taskENTER_CRITICAL(&lock)`. Turning interrupts off, or `vTaskSuspendAll`, only affects the core it runs on.
- A task that uses `float` gets pinned to the core it is on. `float` in an interrupt handler is not supported by default.
- Pin a task with `xTaskCreatePinnedToCore`. `rtos_report` flags a task that is starved on the only core it may use.

## Build and flash

`idf.py build`, then `idf.py -p PORT flash`. If `idf.py` isn't found, the ESP-IDF environment isn't loaded in this shell. Settings live in `sdkconfig.defaults`; `sdkconfig` is generated.

**eFuses are permanent.** So are flash encryption and secure boot: once they are switched on in `menuconfig`, the *first boot* burns fuses. Never enable them, and never run `espefuse burn...`, without the user deciding it for this very board.
