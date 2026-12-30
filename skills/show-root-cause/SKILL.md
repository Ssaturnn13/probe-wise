---
name: show-root-cause
description: Draw a debugging session as a graph that leads from the symptom to the real cause, with the board readings behind every step. Use when the user asks where the real issue is or wants to see, understand or share a diagnosis, and at the end of any board diagnosis that took more than one step.
---

# Show where the real problem is

`debug_map` writes one HTML file: the path from symptom to cause as a graph, then drawings made from the readings you cite. It checks your citations. It can't check your reasoning, so that part is on you.

1. **Get the evidence first**, with the skill that fits (crash-debug, rtos-tasks, interrupts, …). Each answer ends with a number like `[P7]`. Those numbers are what you cite. An answer that isn't in the notebook, such as a shell command's output, can't be cited: repeat it through a probe tool, or leave the step assumed.
2. **Build the chain downwards.** Start with what the user saw. Under each step, ask "why?" and add the step that answers it. Stop at something the user can change: a line of code, a setting, a wire. "It hit a BusFault" is never the cause.
3. **Copy the words that prove the step**, from the answer itself: `"P7: BFAR=0xc0000002"`. Then ask whether those words would convince someone who doubts you. If not, take another reading.
4. **Keep what you ruled out**, with the reading that ruled it out. It saves the user from checking it again.
5. **Put other bugs you noticed** in as `open` steps, not on the main path.
6. **Call `debug_map`**, then give the user the verdict in one sentence, the file's path, and the text version. Open the file for them if you can (`open`, `xdg-open` or `start`).

## Which kind of step

| Kind | Use it for |
|---|---|
| symptom | What the user saw. `"user: …"` is fine as evidence here |
| finding | A step on the way. Without evidence it is drawn dashed, as assumed |
| cause | The thing to change. Needs evidence from the board, the code or a manual |
| ruled_out | A suspect that a reading cleared |
| open | Not checked yet, or a different problem |

## Which readings add a drawing

| Cite | The page then shows |
|---|---|
| `fault_report`, `crash_log_decode` | The call chain, with the source around the failing line |
| `rtos_report` | Which task waits for what, deadlock rings, the most stack each task ever used |
| `signal_record`, `signal_load` | The signals as waves over time, a small one inside the step itself, and a mark at the moment you quote |
| `irq_report` (Cortex-M) | Interrupts by priority, the FreeRTOS limit, and the ones on the wrong side of it |

## Show it as a wave

A wave says more than words when something *stops*, *jitters*, comes *too late* or happens *in the wrong order*. No extra equipment is needed for the first two rows.

| What changes | How to get it |
|---|---|
| Over milliseconds or slower: a counter, a state, a pin, which task holds a lock | `signal_record(["g_count", "g_state", "PA5", "holder of g_lock"])`. It says how far apart its samples were. Never draw a conclusion about anything shorter |
| Fast: a bus, a pin, a voltage | Let the chip record itself. An ADC that already runs with DMA fills a buffer: load that. For pins, add a temporary timer that triggers DMA from the port's input register to an array, stop when it is full, and call `signal_load("g_buf", sample_rate_hz, {"SCL": "bit 6"})`. Which timer and DMA channel can reach the port is in the reference manual: look it up |
| Faster than the DMA can go, or the chip itself may be at fault | Logic analyzer or scope. Save VCD or CSV, then `signal_load("capture.vcd")` |

- Record the suspect **together with something that should be healthy**, such as another task's counter. The page then shows one stopping while the other goes on.
- Quote the line with the time: `"P4: g_count stops changing at 812.4000 ms"`. That puts the mark in the picture.
- `decode="i2c scl=SCL sda=SDA"` or `"uart rx=RX baud=115200"` finds missing answers, a stuck bus, framing errors and a wrong baud rate.
- Take the sample rate from the timer or ADC registers. A guessed rate makes every time in the picture wrong.
- Recording through a GDB server stops the CPU for each sample. The firmware then runs slower, and a bug that depends on timing can vanish.
- After the fix, record the same signals again and cite them in `fix_check`.

## While you are still searching

Draw the map early when the search is long: symptom, what you know, and the suspects as `open` steps. The page says "Cause not found yet". Call the tool again with the same `name` after each test, and the file updates.

## After the fix

Rebuild, flash, reproduce the original trigger, and read the board again. Then call `debug_map` once more with `fix` and `fix_check`, citing the new reading. Only then does the page say the fix was checked on the board. Choose words that show the *symptom* is gone, not just that the board runs.

## Easy to get wrong

- **The first oddity is not the cause.** Ask of each cause: would removing it make the symptom go away? Test that when you can.
- **A title that says more than the evidence.** If the page says "Likely cause, not proven", don't tell the user it's found.
- **Too much.** Four to eight steps read well. Fourteen is the limit.
- Short step texts, in the user's words. The numbers belong in the evidence.
- The page can contain source code, variable values and serial output. Say so before the user shares it.
