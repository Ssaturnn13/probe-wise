---
name: serial-buses
description: Debug or write UART, I2C, SPI and CAN communication on microcontrollers: no response, garbage, stuck bus, missing ACK, lost bytes. Use when a device does not answer or data is wrong.
---

# Serial buses

Work from the wire inwards, and don't change code until you know which layer fails.

1. **Wiring**: schematic-reading skill. Right pins, pull-ups, supply, chip select, address straps.
2. **Pins**: `pin_state` on each. Alternate function mode, the right AF number, open-drain for I2C.
3. **Clocks**: is the peripheral's clock on, and at what frequency? `power_report`.
4. **Registers**: `reg_read("I2C1")`. Status and data registers are skipped because reading changes them. Use `force=true` only once you accept that.
5. **The other device**: read its datasheet for address, mode, maximum speed and start-up time.

## UART
- Readable but wrong now and then: baud error. Work it out from the real peripheral clock; the two ends together should stay within about 2%.
- All garbage: wrong clock assumption, or swapped levels (RS-232 is not logic level).
- Reception stops for good: an overrun. On STM32 the ORE flag must be cleared, and ST's HAL ends an ongoing reception when it sees one. Use DMA or an interrupt with a ring buffer.
- `serial_exchange` talks to the port from this computer.

## I2C
- Address: the datasheet may give 7 bits (0x3C) or 8 (0x78). ST's HAL wants it shifted left by one; Zephyr and Linux want 7 bits.
- No ACK for any address: power, pull-ups, or SDA and SCL swapped. Scan the bus before suspecting the driver.
- **BUSY forever**: a device holds SDA low after an interrupted transfer. Toggle SCL as a GPIO up to nine times until SDA is released, send a STOP, then reset the peripheral.
- On STM32F1/F2/F4/L1, ADDR clears by reading SR1 then SR2 (RM0090 p.846). A debugger that reads those registers changes the outcome.
- F0, F3, F7, G, H7, L4 and later have a different I2C block with a TIMINGR register. Code from one doesn't fit the other.

## SPI
- All 0xFF or 0x00: chip select, MISO wiring, or the device has no power. Read its ID register first.
- Shifted by one bit: wrong CPOL/CPHA. Take the mode from the device's timing diagram with `doc_image`.
- The last byte is cut: chip select was released on TXE. Wait until BSY clears.
- Every byte sent also receives one. Not reading it causes an overrun.

## CAN
- A lone node never gets an ACK, so it retransmits and goes error passive. You need a second node, or loopback mode.
- Check for 120 ohm at both ends: about 60 ohm between CANH and CANL with the power off.
- All nodes need the same bit rate, and a similar sample point (often 75 to 87.5%).
- Read the error counters and last error code: `reg_read("CAN1.ESR")`.
- Nothing is received although the bus is fine: the receive filters. With none configured, bxCAN accepts nothing.

Ask for a logic analyser or scope capture when registers look right and it still fails. Say exactly which signals to capture and what you expect to see.
