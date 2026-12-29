---
name: zephyr-project
description: Work in a Zephyr RTOS project: devicetree overlays, Kconfig, west builds, drivers and boards. Use when the project has prj.conf, west.yml or .overlay files, or for Zephyr build and devicetree errors. For running threads, use rtos-tasks.
---

# Zephyr projects

Zephyr changes between releases. **Read the version first** (`zephyr/VERSION`) and take APIs, bindings and samples from *that* tree, not from memory.

- Build: `west build -b <board> <app>`; add `-p` for a clean build after changing board or devicetree. Boards: `west boards | grep <name>`. Names can carry a qualifier: `nucleo_h745zi_q/stm32h745xx/m7`.
- **What was really built** is in the build folder. Look there before reasoning about source files:
  - `build/zephyr/zephyr.dts`: the final devicetree
  - `build/zephyr/.config`: the final configuration
  - `build/zephyr/include/generated/`: the generated macros
- Set `elf` in the board profile to `build/zephyr/zephyr.elf`.

## Devicetree

- Hardware goes in an overlay (`boards/<board>.overlay` or `app.overlay`), not in C.
- Which properties a node takes is in its binding: search `dts/bindings` for the `compatible` string.
- `undefined reference to __device_dts_ord_N`: the node exists, but no driver was built for it. Either its status isn't `"okay"`, or the driver's Kconfig option is off. Find N in `build/zephyr/include/generated/zephyr/devicetree_generated.h`.
- Pins on STM32: `pinctrl-0 = <&usart2_tx_pa2 ...>`. The names come from the `hal_stm32` module's dtsi for that exact package.
- Always check `device_is_ready()` (or `gpio_is_ready_dt`) before use.

## Kconfig

- An option in `prj.conf` that didn't take effect has an unmet dependency. Compare with `.config` and read the warning: Zephyr treats a mismatch as an error or a warning depending on the case. `west build -t menuconfig` shows what it depends on.
- An undefined symbol usually means it was renamed or removed in this version. Look in the migration guide under `doc/releases`.

## Debugging

- Set `CONFIG_DEBUG_THREAD_INFO=y` and the options listed in rtos-tasks, so that `rtos_report` can list threads.
- Priority: lower number = more urgent. Negative numbers are cooperative: they are not preempted by other threads until they block or yield.
- `printk` in an interrupt works but can take milliseconds. Prefer deferred logging (`CONFIG_LOG_MODE_DEFERRED`).
- Test without a board: `-b qemu_cortex_m3` or `-b native_sim`, and `west twister -T <dir>`.
