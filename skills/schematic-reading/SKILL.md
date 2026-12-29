---
name: schematic-reading
description: Find out what a pin, net or part is connected to, from a schematic PDF or netlist, and check it against the firmware. Use when code touches a GPIO, bus address, power rail, crystal or connector, or when software looks right but the hardware does not respond.
---

# Read the schematic

1. If `netlist` is set in the board profile, use `netlist_query("PA5")`. It is exact. If not, suggest exporting one (KiCad: File > Export > Netlist): it beats reading the drawing.
2. Otherwise `schematic_find(doc, "PA5")`. It lists every place the label occurs and shows a close-up. Go through the matches with `show=2`, `show=3`: the MCU sheet shows the pin, and another sheet shows what is on the other end.
3. No text match means the drawing is scanned or outlined: go through the pages with `doc_image`, whole page first, then crop.

Trace the whole path, and write it down as: pin, net, series part, device, other side. Look for:
- **Polarity.** LED to ground is active high, LED to VDD is active low. The same goes for buttons, resets, chip selects and enables.
- **Pull-ups.** I2C needs them. If there are none, the internal ones are too weak for anything but slow, short buses.
- **"Not fitted" / DNP / NC** and solder bridges (SB) and jumpers (JP). A drawn connection may not exist on the board.
- **Shared pins.** On discovery boards one pin often serves a sensor, an audio chip and a header.
- **Address straps** (A0, SA0, SDO) that set an I2C address, and whether the datasheet's address is 7-bit or already shifted.
- **Crystal.** Its frequency has to match `HSE_VALUE`. Nucleo boards often feed the ST-Link's clock output into HSE instead (bypass mode).

Then compare with the board: `pin_state("PA5")` shows the mode, alternate function and level the firmware really set. Check the AF number in the datasheet's alternate-function table.

Say which sheet and page each connection came from, and which ones you read from a picture instead of a netlist.
