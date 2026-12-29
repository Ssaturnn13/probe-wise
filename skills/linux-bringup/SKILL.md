---
name: linux-bringup
description: Bring up and debug embedded Linux on an Arm Cortex-A board: boot chain, U-Boot, kernel boot failures, device tree, drivers that do not probe, and starting the Cortex-M core with remoteproc. Use with a serial console or SSH to the board.
---

# Embedded Linux on the board

The debug probe matters less here. The serial console is the main tool: set `serial_port` and `serial_baud` in the board profile. Use `serial_exchange` for boot logs and U-Boot, `linux_console_run` for commands at a shell prompt, and SSH if the board is on the network. rtos_report and fault_report are for Cortex-M only.

## It doesn't boot. How far did it get?

Capture the whole log from power-on, and find the last stage that spoke:

| Last output | Look at |
|---|---|
| Nothing | Boot switches, power, the console's port and baud, whether the card was written properly |
| First stage (TF-A or SPL) | DDR settings, partition layout, wrong device tree for the board |
| U-Boot prompt | `printenv bootcmd`, whether it finds kernel and device tree, `extlinux.conf` |
| "Starting kernel ..." then silence | Wrong `console=`, or it died before the console was up: add `earlycon` |
| Kernel panic: unable to mount root | `root=`, a missing storage or filesystem driver, wrong partition |
| Starts, then no login | systemd: `systemctl --failed`, `journalctl -b -p err` |

Read a panic from its **first** error. What follows is fallout.

## A device doesn't work

1. Is it in the *running* device tree? `ls /proc/device-tree/...`, or `dtc -I fs /proc/device-tree`. The one you edited may not be the one that booted.
2. `status = "okay"`? And its bus as well?
3. Does the `compatible` string match a driver that is built? Search the kernel source, then check `/proc/config.gz` or the build's `.config`.
4. Did it probe? `dmesg | grep -i <name>`, `/sys/bus/*/drivers/*/`, `cat /sys/kernel/debug/devices_deferred`. Deferred means that something it needs (a regulator, clock or GPIO) isn't there.
5. Pins: `/sys/kernel/debug/pinctrl/*/pinmux-pins`. Interrupts: `/proc/interrupts`, does the count rise?
6. Take each property from the binding in `Documentation/devicetree/bindings` of **this** kernel version.

I2C from user space: `i2cdetect -y <bus>`. Don't scan a bus that holds a power management chip or EEPROM without asking.

## The Cortex-M core on STM32MP1 and MP2

- The device tree must give the M core its memory and peripherals. A peripheral belongs to one side only.
- The firmware goes to `/lib/firmware`, then:
  `echo fw.elf > /sys/class/remoteproc/remoteproc0/firmware; echo start > /sys/class/remoteproc/remoteproc0/state`
- Its log: `/sys/kernel/debug/remoteproc/remoteproc0/trace0`, if the firmware has a trace buffer in its resource table.
- It runs without an MMU at a fixed address. Its linker script must match the reserved memory in the device tree.
- Once it runs, the ST-Link and the Cortex-M tools can work on that core through OpenOCD (`backend = gdb`). Halting it can upset Linux drivers that talk to it.

## Ask first

`saveenv`, `env default`, writing to `/dev/mmcblk*`, `flash_erase`, and any fuse command. Fuses are permanent.
