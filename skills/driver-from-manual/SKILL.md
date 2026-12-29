---
name: driver-from-manual
description: Write or review a bare-metal, HAL, LL or CMSIS driver for a peripheral or an external chip from its manual or datasheet. Use when creating register-level code, porting between STM32 families, or reviewing whether code matches the manual.
---

# Write a driver from the manual

The failure to avoid: code that looks right and is written from memory of a *different* chip.

1. **Collect** before writing: the peripheral's chapter for this chip, its register list (`svd_describe`), the pin's alternate function (datasheet), the clock enable bit and bus, the DMA request map, the interrupt name, and the errata. More than a few pages: use the `manual-researcher` agent.
2. **Follow the project.** Check which layer it uses (HAL, LL, CMSIS, Zephyr driver API) and copy its error handling and style. Don't mix HAL and direct register access on one peripheral: HAL keeps its own state.
3. **Write the init in the manual's order.** Most chapters have a numbered configuration procedure. Many bits can only be written while the peripheral is disabled. Put the source beside each non-obvious line:
   ```c
   /* RM0090, RCC_CFGR: PPRE1 = 101 is AHB/4, so APB1 = 42 MHz, the limit given there */
   ```
4. **Use the vendor header's names** (`RCC_CFGR_PPRE1_Pos`), not numbers. Check that they exist in the installed header: names differ between families.
5. **Every wait has a timeout.** `while (!(SR & FLAG));` hangs the product when the hardware misbehaves.
6. **Build** with warnings on and fix them.
7. **Check on the board**: flash it, then `reg_read` each register the init wrote, and compare with what you meant. A register that still holds its reset value usually means its clock is off.
8. **Test the function**, starting with the simplest: a loopback, or the device's ID register.

When reviewing, do step 1 yourself and compare. Report each mismatch with its page.

Report which of these you did: built, flashed, registers checked, function tested. "It compiles" says nothing about a driver.
