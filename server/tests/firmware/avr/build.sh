#!/bin/sh
# usage: build.sh <output folder>
set -e
mkdir -p "$1"
avr-gcc -mmcu=atmega328p -Og -gdwarf-4 -g3 -Wall -o "$1/avr.elf" "$(dirname "$0")/main.c"
