#!/bin/sh
# usage: build.sh <FreeRTOS-Kernel folder> <output folder>
set -e
here=$(cd "$(dirname "$0")" && pwd); k=$1; out=$2; mkdir -p "$out"
port="$k/portable/GCC/RISC-V"
for s in 0 1 2 3 4; do
  riscv64-unknown-elf-gcc -march=rv32imac_zicsr -mabi=ilp32 -Os -g3 -ffreestanding -ffunction-sections -Wall -Wno-unused-function -DSCENARIO=$s \
    --specs=picolibc.specs -I"$here" -I"$k/include" -I"$port" -I"$port/chip_specific_extensions/RISCV_MTIME_CLINT_no_extensions" \
    "$here/main.c" "$k/tasks.c" "$k/queue.c" "$k/list.c" "$port/port.c" "$port/portASM.S" "$k/portable/MemMang/heap_4.c" \
    -T"$here/link.ld" -nostartfiles -nostdlib -lgcc -Wl,--gc-sections,--no-warn-rwx-segments -o "$out/s$s.elf"
done
