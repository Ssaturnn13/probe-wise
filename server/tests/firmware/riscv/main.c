/* Test firmware for a bare RV32 core (QEMU's "virt" machine). Each SCENARIO plants one known bug. */
#include "FreeRTOS.h"
#include "queue.h"
#include "semphr.h"
#include "task.h"

typedef struct { uint8_t id; int16_t celsius; const char *label; } sensor_t;
sensor_t g_sensor[2] = {{1, -12, "ambient"}, {2, 85, "motor"}};
volatile uint32_t g_loops;
volatile int g_avg;
SemaphoreHandle_t g_i2c_lock, g_log_lock;
QueueHandle_t g_samples;

void fw_assert(void) { taskDISABLE_INTERRUPTS(); for (;;) {} }
void *memset(void *d, int c, size_t n) { char *p = d; while (n--) *p++ = (char)c; return d; }
void *memcpy(void *d, const void *s, size_t n) { char *p = d; const char *q = s; while (n--) *p++ = *q++; return d; }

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
static void beat_task(void *arg) { (void)arg; for (;;) { g_loops++; vTaskDelay(10); } }
static int __attribute__((noinline)) read_celsius(const sensor_t *s) { return s->celsius; }
static int __attribute__((noinline)) average(const sensor_t *a, const sensor_t *b) { return (read_celsius(a) + read_celsius(b)) / 2; }
static void fault_task(void *arg) {
  (void)arg;
  vTaskDelay(10);
  g_avg = average(&g_sensor[0], (const sensor_t *)0xC0000000u);
  for (;;) {}
}
static void __attribute__((noinline)) crunch(void) { for (volatile int i = 0; i < 1000; i++) {} }
static void hog_task(void *arg) { (void)arg; for (;;) crunch(); }

/* A plain C trap handler, for the firmware with no kernel. */
void __attribute__((interrupt("machine"), aligned(4))) trap_handler(void) { for (;;) {} }

int main(void) {
#if SCENARIO == 4
  __asm volatile("csrw mtvec, %0" ::"r"(trap_handler));
  g_avg = average(&g_sensor[0], (const sensor_t *)0xC0000000u);
#endif
  extern void freertos_risc_v_trap_handler(void);
  __asm volatile("csrw mtvec, %0" ::"r"(freertos_risc_v_trap_handler));
  g_i2c_lock = xSemaphoreCreateMutex();
  g_log_lock = xSemaphoreCreateMutex();
  g_samples = xQueueCreate(8, sizeof(uint32_t));
  *(volatile uint32_t *)(0x0C000000 + 4 * 10) = 3; /* PLIC: UART0, enabled with no handler for it */
  *(volatile uint32_t *)(0x0C002000) = 1u << 10;
  xTaskCreate(beat_task, "beat", 256, 0, 2, 0);
#if SCENARIO == 1
  xTaskCreate(sensor_task, "sensor", 256, 0, 3, 0);
  xTaskCreate(logger_task, "logger", 256, 0, 3, 0);
#elif SCENARIO == 2
  xTaskCreate(fault_task, "fault", 256, 0, 3, 0);
#elif SCENARIO == 3
  xTaskCreate(hog_task, "hog", 256, 0, 5, 0);
#endif
  vTaskStartScheduler();
  for (;;) {}
}

__attribute__((naked, section(".init"))) void _start(void) {
  __asm volatile(".option push\n.option norelax\nla gp, __global_pointer$\n.option pop\nla sp, __freertos_irq_stack_top\n"
                 "la t0, _sbss\nla t1, _ebss\n1: bgeu t0, t1, 2f\nsw zero, 0(t0)\naddi t0, t0, 4\nj 1b\n2: j main");
}
