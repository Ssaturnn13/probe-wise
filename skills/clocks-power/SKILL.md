---
name: clocks-power
description: Configure clocks and low-power modes on microcontrollers, STM32 above all: PLL and prescaler settings, wrong baud rates, Sleep, Stop and Standby, wake-up sources, tickless idle, and finding what draws current. Use for clock setup, high current, or a chip that will not sleep or wake.
---

# Clocks and power

`power_report` shows the sleep setting, every peripheral clock that is on, and the clock tree registers.

## Clocks

1. Find the limits in the **datasheet**, "general operating conditions": maximum for each bus, and how they depend on supply voltage and the regulator's scale.
2. Find the PLL's own limits in the reference manual (input range, VCO range), then work out M, N, P, Q. Write the arithmetic into the code as a comment.
3. Order matters. Going **up**: raise the voltage scale, raise flash wait states and read them back, then switch. Going **down**: switch, then lower the wait states. Too few wait states fail at random.
4. Timers on a divided APB bus usually run at twice the bus clock. That is the usual reason a timer is off by exactly 2.
5. Enable a peripheral's clock, then read the enable register back before touching the peripheral. The first write can otherwise be lost.

Everything wrong by one constant factor (baud rate, delays, timers) = the code assumes a different clock. Compare `SystemCoreClock` with the registers, and `HSE_VALUE` with the crystal on the schematic.

## Low power

- The modes differ in what they keep: RAM, registers, clocks, and which events can wake the chip. Get the table for your chip from the PWR chapter. The names differ between families.
- **After Stop, STM32 chips run on an internal oscillator.** The PLL has to be set up again before anything that depends on the clock.
- It won't sleep: an interrupt is pending (`irq_report`), WFE has a stale event, or SysTick still runs. With FreeRTOS use `configUSE_TICKLESS_IDLE`; with Zephyr, `CONFIG_PM`.
- It won't wake: that event isn't on the list for this mode, or its EXTI line isn't enabled.
- Current too high: clocks left on, floating inputs (set unused pins to analog), pins fighting external pull resistors, and other parts on the board. Check pins with `pin_state`.
- **The debugger distorts this.** DBGMCU's DBG_STOP and DBG_STANDBY keep clocks on in low power, and can survive a reset. Measure after a power cycle, with the probe unplugged.
- The probe loses contact in deep sleep. During development, set the DBGMCU bits or leave a few seconds after reset before sleeping, or you may need `under_reset` to get back in.

Compare the measured current with the datasheet's figure **for the same mode, clock and temperature**, and give both numbers.
