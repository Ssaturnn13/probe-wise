/* Test firmware for an STM32F405, run in QEMU. Each SCENARIO plants one known bug. */
#include "FreeRTOS.h"
#include "queue.h"
#include "semphr.h"
#include "task.h"

#define REG(a) (*(volatile uint32_t *)(a))
#define USART1_SR REG(0x40011000)
#define USART1_DR REG(0x40011004)
#define USART1_BRR REG(0x40011008)
#define USART1_CR1 REG(0x4001100C)

typedef struct { uint8_t id; int16_t celsius; float gain; const char *label; } sensor_t;
sensor_t g_sensor[2] = {{1, -12, 1.5f, "ambient"}, {2, 85, 0.25f, "motor"}};
volatile uint32_t g_loops;
SemaphoreHandle_t g_i2c_lock, g_log_lock;
QueueHandle_t g_samples;

/* A minimal SEGGER RTT control block: one up and one down channel. */
typedef struct { const char *name; char *buf; uint32_t size; volatile uint32_t wr, rd; uint32_t flags; } rtt_chan_t;
static char rtt_up[256], rtt_down[32];
struct { char id[16]; int32_t n_up, n_down; rtt_chan_t up[1], down[1]; } _SEGGER_RTT;

static void rtt_init(void) {
  const char *id = "SEGGER RTT";
  _SEGGER_RTT.n_up = _SEGGER_RTT.n_down = 1;
  _SEGGER_RTT.up[0] = (rtt_chan_t){"Terminal", rtt_up, sizeof rtt_up, 0, 0, 0};
  _SEGGER_RTT.down[0] = (rtt_chan_t){"Terminal", rtt_down, sizeof rtt_down, 0, 0, 0};
  for (int i = 0; id[i]; i++) _SEGGER_RTT.id[i] = id[i];
}
static void rtt_puts(const char *s) {
  rtt_chan_t *c = &_SEGGER_RTT.up[0];
  for (; *s; s++) {
    uint32_t next = (c->wr + 1) % c->size;
    if (next == c->rd) return;
    c->buf[c->wr] = *s;
    c->wr = next;
  }
}
static void uart_puts(const char *s) {
  for (; *s; s++) {
    while (!(USART1_SR & (1u << 7))) {}
    USART1_DR = (uint8_t)*s;
  }
}
void fw_assert(void) { taskDISABLE_INTERRUPTS(); for (;;) {} }

/* ---- deadlock: the two tasks take the same locks in opposite order */
static void sensor_task(void *arg) {
  (void)arg;
  xSemaphoreTake(g_i2c_lock, portMAX_DELAY);
  vTaskDelay(20);
  xSemaphoreTake(g_log_lock, portMAX_DELAY);
  for (;;) vTaskDelay(1000);
}
static void logger_task(void *arg) {
  (void)arg;
  vTaskDelay(5);
  xSemaphoreTake(g_log_lock, portMAX_DELAY);
  vTaskDelay(20);
  xSemaphoreTake(g_i2c_lock, portMAX_DELAY);
  for (;;) vTaskDelay(1000);
}
static void consumer_task(void *arg) {
  (void)arg;
  uint32_t v;
  for (;;) xQueueReceive(g_samples, &v, portMAX_DELAY);
}
static void __attribute__((noinline)) deep(volatile char *p, int n) {
  volatile char pad[48];
  for (unsigned i = 0; i < sizeof pad; i++) pad[i] = p ? p[0] : (char)n;
  if (n) deep(pad, n - 1);
}
static void tight_task(void *arg) { (void)arg; deep(0, 5); for (;;) vTaskDelay(500); }

static void beat_task(void *arg) {
  (void)arg;
  for (;;) {
    g_loops++;
    rtt_puts("beat\n");
    if (USART1_SR & (1u << 5)) { /* echo what the host sends */
      char c[2] = {(char)USART1_DR, 0};
      uart_puts("got ");
      uart_puts(c);
      uart_puts("\n");
    }
    vTaskDelay(10);
  }
}

/* ---- fault: a NULL struct pointer, two calls deep */
static int __attribute__((noinline)) read_celsius(const sensor_t *s) { return s->celsius; }
static int __attribute__((noinline)) average(const sensor_t *a, const sensor_t *b) { return (read_celsius(a) + read_celsius(b)) / 2; }
volatile int g_avg;
static void fault_task(void *arg) {
  (void)arg;
  vTaskDelay(10);
  g_avg = average(&g_sensor[0], (const sensor_t *)0xC0000000u);
  for (;;) {}
}
/* ---- hog: a busy task that starves the one below it */
static void __attribute__((noinline)) crunch(void) { for (volatile int i = 0; i < 1000; i++) {} }
static void hog_task(void *arg) { (void)arg; for (;;) crunch(); }

void USART6_IRQHandler(void) { /* enabled at priority 0: too urgent to call the kernel */
  uint32_t v = 1;
  BaseType_t woken = pdFALSE;
  xQueueSendFromISR(g_samples, &v, &woken);
  portYIELD_FROM_ISR(woken);
}

/* ---- what a timer and DMA would leave in RAM: one port sampled at 1 MHz with I2C on bits 6 and 7, and two interleaved ADC channels */
uint16_t g_port[1200], g_adc[400];
static unsigned port_n;
static void bus(int scl, int sda) { for (int i = 0; i < 5 && port_n < 1200; i++) g_port[port_n++] = (uint16_t)(scl << 6 | sda << 7 | 0x0101); }
static void i2c_byte(unsigned v) { for (int i = 8; i >= 0; i--) { bus(0, v >> i & 1); bus(1, v >> i & 1); } bus(0, 0); } /* 8 bits and the answer */
static void i2c_frame(unsigned a, unsigned b, int answered) {
  bus(1, 1); bus(1, 0); bus(0, 0);
  i2c_byte(a << 1 | !answered);
  if (answered) i2c_byte(b << 1);
  bus(1, 0); bus(1, 1);
}
static void fill_samples(void) {
  i2c_frame(0x90, 0x1A, 1);
  i2c_frame(0x92, 0, 0);
  while (port_n < 1200) bus(1, 1);
  for (int i = 0; i < 200; i++) { g_adc[2 * i] = (uint16_t)(2048 + (i % 50) * 10); g_adc[2 * i + 1] = i > 120 && i < 130 ? 900 : 3000; }
}

int main(void) {
  fill_samples();
  rtt_init();
  USART1_BRR = 729;
  USART1_CR1 = (1u << 13) | (1u << 3) | (1u << 2);
  uart_puts("boot\n");
  g_i2c_lock = xSemaphoreCreateMutex();
  g_log_lock = xSemaphoreCreateMutex();
  g_samples = xQueueCreate(8, sizeof(uint32_t));
  REG(0xE000E100 + 8) = 1u << (71 - 64); /* USART6 */
  REG(0xE000E100) = 1u << 6;             /* EXTI0, with no handler */
  xTaskCreate(beat_task, "beat", 160, 0, 2, 0);
#if SCENARIO == 1
  xTaskCreate(sensor_task, "sensor", 160, 0, 3, 0);
  xTaskCreate(logger_task, "logger", 160, 0, 3, 0);
  xTaskCreate(consumer_task, "consumer", 160, 0, 4, 0);
  xTaskCreate(tight_task, "tight", 176, 0, 1, 0);
#elif SCENARIO == 2
  REG(0xE000ED24) |= 7u << 16;
  xTaskCreate(fault_task, "fault", 160, 0, 3, 0);
#elif SCENARIO == 3
  xTaskCreate(hog_task, "hog", 160, 0, 5, 0);
#endif
  vTaskStartScheduler();
  for (;;) {}
}

extern uint32_t _estack, _sidata, _sdata, _edata, _sbss, _ebss;
void Reset_Handler(void) {
  REG(0xE000ED88) |= 0xFu << 20; /* FPU on */
  for (uint32_t *s = &_sidata, *d = &_sdata; d < &_edata;) *d++ = *s++;
  for (uint32_t *d = &_sbss; d < &_ebss;) *d++ = 0;
  main();
}
void Default_Handler(void) { for (;;) {} }
void HardFault_Handler(void) { for (;;) {} }
void BusFault_Handler(void) { for (;;) {} }
void SVC_Handler(void);
void PendSV_Handler(void);
void SysTick_Handler(void);
#define D Default_Handler
__attribute__((section(".isr_vector"), used)) void (*const g_vectors[16 + 82])(void) = {
  (void (*)(void))&_estack, Reset_Handler, D, HardFault_Handler, D, BusFault_Handler, D, 0, 0, 0, 0, SVC_Handler, D, 0, PendSV_Handler, SysTick_Handler,
  [16 ... 16 + 70] = D, [16 + 71] = USART6_IRQHandler, [16 + 72 ... 16 + 81] = D };
/* newlib's memcpy and memset are enough; no other libc is used */
