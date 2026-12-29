#!/bin/sh
# usage: build.sh <chip: esp32, esp32c3> <output folder>. Needs an ESP-IDF shell (IDF_PATH and its tools on PATH).
set -e
here=$(cd "$(dirname "$0")" && pwd); chip=$1; out=$2; mkdir -p "$out"
cd "$out"
for s in 0 1 2 3; do
  cmake -G Ninja -S "$here" -B "$out/build" -DIDF_TARGET="$chip" -DSCENARIO=$s -DSDKCONFIG="$out/sdkconfig" -DPYTHON_DEPS_CHECKED=1 \
    -DPYTHON="${IDF_PYTHON:-python3}" > "$out/cmake.log" 2>&1
  ninja -C "$out/build" > "$out/ninja.log" 2>&1
  cp "$out/build/bench.elf" "$out/s$s.elf"
  (cd "$out/build" && "${IDF_PYTHON:-python3}" -m esptool --chip "$chip" merge-bin --pad-to-size 2MB -o "$out/s$s.bin" @flash_args > /dev/null)
done
