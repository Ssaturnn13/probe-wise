ENTRY(_start)
MEMORY { RAM (rwx) : ORIGIN = 0x80000000, LENGTH = 512K }
SECTIONS {
  .text : { KEEP(*(.init)) *(.text*) *(.rodata*) *(.srodata*) . = ALIGN(4); } > RAM
  .data : { *(.data*) __global_pointer$ = . + 0x800; *(.sdata*) . = ALIGN(4); } > RAM
  .bss (NOLOAD) : { _sbss = .; *(.sbss*) *(.bss*) *(COMMON) . = ALIGN(16); _ebss = .; . += 4096; __freertos_irq_stack_top = .; } > RAM
}
