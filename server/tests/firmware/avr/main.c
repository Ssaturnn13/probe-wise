/* Test firmware for an ATmega328P (Arduino Uno), run in QEMU. */
#include <avr/interrupt.h>
#include <avr/io.h>
#include <stdint.h>

typedef struct { uint8_t id; int16_t celsius; const char *label; } sensor_t;
sensor_t g_sensor[2] = {{1, -12, "ambient"}, {2, 85, "motor"}};
sensor_t *g_hot = &g_sensor[1];
volatile uint16_t g_loops;
volatile uint32_t g_ticks;

ISR(TIMER1_COMPA_vect) { g_ticks++; }
static void __attribute__((noinline)) spin(uint8_t n) { while (n) g_loops++; }
static void __attribute__((noinline)) work(uint8_t n) { spin(n); g_loops = g_hot->celsius; }

int main(void) {
  OCR1A = 2000; /* QEMU models the 16-bit timer only */
  TCCR1B = (1 << WGM12) | (1 << CS11);
  TIMSK1 = 1 << OCIE1A;
  sei();
  for (;;) work(1);
}
