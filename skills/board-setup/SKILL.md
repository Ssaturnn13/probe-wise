---
name: board-setup
description: Set up a board for the first time, or fix a failing probe connection: find the probe, identify the chip, index the manuals, and write the board profile. Use when there is no .probewise/board.toml, or probe_connect fails.
---

# Set up the bench

Goal: a board profile that every other skill can rely on. Ask the user only for what you can't find out.

1. Which CPU? Arm Cortex-M goes on with this list. RISC-V, ESP32 and AVR: see "Not an Arm chip" below, then come back to step 2.
   `probe_list`. More than one probe: set `probe_uid`.
2. Look in the project for what is already there: `*.ioc` (names the exact STM32 part), linker script, `prj.conf` or `west.yml` (Zephyr), `FreeRTOSConfig.h`, `sdkconfig` (ESP-IDF, names the chip as CONFIG_IDF_TARGET), `bblayers.conf` (Yocto), built `*.elf`, `*.svd`, `*.pdf`, `*.net`.
3. `board_profile` with what you found: `chip`, `board`, `elf`, `rtos`.
4. **Ask the user**: is it safe to stop the CPU at any moment on this board, and what is connected that could move, heat up or transmit? Record it as `halt_ok` and `safety_notes`. Don't guess either one.
5. `probe_connect`. Compare the chip ID it reports with `chip`. The ID names a family, so it can catch a wrong part number but not confirm the exact one: that is printed on the package.
6. Registers need an SVD file. STM32: https://github.com/modm-io/cmsis-svd-stm32 has ST's files by family. ESP32: https://github.com/espressif/svd. Others: the vendor's CMSIS pack or SDK. Save it in the project and set `svd`.
7. `docs_add` on the folder of PDFs. For real answers you need the reference manual, the datasheet, the core's programming manual, the **errata sheet** and the board's schematic. Tell the user which are missing.
8. If a serial port is wired up, `serial_ports`, then set `serial_port` and `serial_baud`.
9. To flash through pyOCD the chip's pack must be installed: `uvx pyocd pack install <part>`. Without it everything except flashing still works.

## Not an Arm chip

`probe_list` and `backend = pyocd` only cover Arm. For the rest, start a GDB server in the background, then set `backend = gdb`, `gdb_address` and `gdb_server`. Set `chip` and `elf` **before** connecting, because register numbers depend on them.

| Chip | Server |
|---|---|
| ESP32 family | Espressif's OpenOCD: see the esp32-idf skill |
| Other RISC-V (GD32V, CH32V, FE310, RP2350's RISC-V cores) | The OpenOCD or debugger that the chip vendor ships, or JLinkGDBServer. Take the config file from the board's manual |
| AVR | A GDB server for your debugger, such as Bloom or avarice. Many boards only have a bootloader: then use the serial port |

These servers stop the CPU for every read, so ask about `halt_ok` first.

## If the connection fails

| Symptom | Likely cause |
|---|---|
| No probe found | Charge-only cable, missing driver (Windows) or udev rule (Linux), or another program holds the probe |
| Probe found, chip silent | Board unpowered, SWDIO/SWCLK/GND not wired, or the ST-Link's CN jumpers disconnect the on-board chip |
| Worked until new firmware ran | The firmware reuses PA13/PA14 or enters a deep sleep: `probe_connect(under_reset=true)`, needs NRST wired |
| Connects, but flash reads fail | Read-out protection is on. Removing it erases the chip, so that is the user's decision |

Other probe routes: set `backend = gdb`, start the server yourself (`openocd`, `ST-LINK_gdbserver`, `JLinkGDBServer`, Black Magic), and set `gdb_address` and `gdb_server`. That route stops the CPU briefly for every read.
