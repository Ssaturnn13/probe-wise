---
name: manual-lookup
description: Get a trustworthy answer out of long chip documents: reference manual, datasheet, programming manual, errata, user manual. Use for any question about registers, bits, electrical limits, timing, pin functions or chip behaviour, before writing code that depends on it.
---

# Answer from the manuals

Which document answers what:

| Question | Document |
|---|---|
| Registers, bits, how a peripheral works, DMA request maps | Reference manual (RM) |
| Which pin does what, max clocks, voltage, current, timing | Datasheet (DS) |
| Core registers, faults, NVIC, MPU, instructions | Programming manual (PM) or Arm's manual |
| "It should work but doesn't" | Errata sheet (ES), always |
| Jumpers, connectors, what is wired where | Board user manual (UM) and schematic |

1. Register: `doc_register("TIM2_CR1")`. Behaviour: `doc_search` with the manual's words, not yours ("wait states", not "flash speed").
2. Open the page with `doc_read`. Use `layout=true` for tables, `doc_image` for figures and timing diagrams. Never answer from a snippet.
3. **Check the chapter is for this chip.** RM0090 has two RCC chapters, two PWR_CR and two FLASH_ACR definitions with different bits. Results marked WRONG PART are for another chip.
4. Check table footnotes. "Available on STM32F42xxx only" is often a footnote on a single cell.
5. Search the errata for the peripheral. The chip's revision ID comes from `probe_connect`.
6. Cite every fact: "RM0090 p.228". If you did not find it, say so. Don't fill in from memory.

If documents disagree: errata beats the reference manual, the datasheet beats the reference manual on electrical limits and pin functions, and the board beats both. `reg_read` shows what the silicon really holds.

For a question that needs more than about five pages of reading, hand it to the `manual-researcher` agent so the text stays out of this conversation.
