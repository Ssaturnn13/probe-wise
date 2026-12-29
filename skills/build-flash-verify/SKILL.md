---
name: build-flash-verify
description: Build firmware, flash it to the board and prove that the change works, including size checks, flash protection and recovery. Use for any build-flash-test loop, or when flashing fails.
---

# Build, flash, verify

1. **Build** with the project's own command (CMake preset, make, STM32CubeIDE headless, west, PlatformIO). Don't invent one. Keep `-g`; it adds nothing to flash.
2. **Check the size** against the linker script. Look at RAM as well as flash. Stacks and heap that are allocated at run time don't show up.
3. **Point the profile at the new ELF** if its path changed.
4. **Flash** with `flash_program`, which checks the result. It replaces what is on the board, so if the user may want the old firmware back, save it first:
   `STM32_Programmer_CLI -c port=SWD -u 0x08000000 <size> backup.bin`
   With `backend = gdb`, use the vendor's tool: `idf.py flash` for ESP32, `avrdude` for AVR.
5. **Verify the change itself**: decide beforehand what you expect to see, then look: `rtt_read`, `serial_exchange`, `var_read`, `reg_read`, `rtos_report`. Check that `fault_report` is clean and that uptime grows, so that it isn't in a reset loop.
6. **Report** what you saw, with the output. If something could not be checked from here, such as an LED or a motor, ask the user to look, and say exactly what for.

If the board no longer behaves after three tries, stop and go back to the last version that worked. Then change one thing at a time.

## Never without the user typing it themselves

- **Read-out protection level 2** (`rdp=0xCC`). It locks the debug port for ever.
- OTP memory and fuses, including ESP32 eFuses. Turning on flash encryption or secure boot in ESP-IDF burns them at the next boot.
- AVR fuses and lock bits, unless the user names the value: a wrong clock or reset fuse shuts the programmer out.

## Only after asking, with the consequence stated

- Option bytes: a wrong boot or watchdog setting can stop the chip from starting.
- Mass erase, and removing RDP level 1, which erases all flash: calibration data and keys are lost.
- Writing over a bootloader. Check the linker script's origin.

## Flashing fails

Sector protected: read the option bytes. Can't connect: see board-setup. Verify fails at random: supply voltage, or too high an SWD clock with long wires.
