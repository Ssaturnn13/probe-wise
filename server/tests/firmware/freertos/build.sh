#!/bin/sh
# usage: build.sh <FreeRTOS-Kernel folder> <output folder>
set -e
here=$(cd "$(dirname "$0")" && pwd); k=$1; out=$2; mkdir -p "$out"
for s in 0 1 2 3; do
  arm-none-eabi-gcc -mcpu=cortex-m4 -mthumb -mfloat-abi=hard -mfpu=fpv4-sp-d16 -Os -g3 -ffunction-sections -Wall -DSCENARIO=$s \
    -Wno-unused-function -I"$here" -I"$k/include" -I"$k/portable/GCC/ARM_CM4F" "$here/main.c" "$k/tasks.c" "$k/queue.c" "$k/list.c" \
    "$k/portable/GCC/ARM_CM4F/port.c" "$k/portable/MemMang/heap_4.c" -T"$here/link.ld" -nostartfiles --specs=nano.specs --specs=nosys.specs \
    -Wl,--gc-sections -o "$out/s$s.elf" 2>&1 | grep -vE 'is not implemented|warning: .*nosys|in function|LOAD segment' || true
  test -f "$out/s$s.elf"
done
