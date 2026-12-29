/* Test firmware for ESP-IDF chips, run in Espressif's QEMU. Each SCENARIO plants one known bug. */
#include <stdint.h>
#include <stdio.h>
#include "freertos/FreeRTOS.h"
#include "freertos/queue.h"
#include "freertos/semphr.h"
#include "freertos/task.h"

typedef struct { uint8_t id; int16_t celsius; float gain; const char *label; } sensor_t;
sensor_t g_sensor[2] = {{1, -12, 1.5f, "ambient"}, {2, 85, 0.25f, "motor"}};
volatile uint32_t g_loops;
volatile int g_avg;
SemaphoreHandle_t g_i2c_lock, g_log_lock;
QueueHandle_t g_samples;

static void sensor_task(void *arg) {
  xSemaphoreTake(g_i2c_lock, portMAX_DELAY);
  vTaskDelay(20);
  xSemaphoreTake(g_log_lock, portMAX_DELAY);
  for (;;) vTaskDelay(1000);
}
static void logger_task(void *arg) {
  vTaskDelay(5);
  xSemaphoreTake(g_log_lock, portMAX_DELAY);
  vTaskDelay(20);
  xSemaphoreTake(g_i2c_lock, portMAX_DELAY);
  for (;;) vTaskDelay(1000);
}
static void consumer_task(void *arg) {
  uint32_t v;
  for (;;) xQueueReceive(g_samples, &v, portMAX_DELAY);
}
static void beat_task(void *arg) { for (;;) { g_loops++; vTaskDelay(1); } }

static int __attribute__((noinline)) read_celsius(const sensor_t *s) { return s->celsius; }
static int __attribute__((noinline)) average(const sensor_t *a, const sensor_t *b) { return (read_celsius(a) + read_celsius(b)) / 2; }
static void fault_task(void *arg) {
  vTaskDelay(20);
  g_avg = average(&g_sensor[0], NULL);
  for (;;) {}
}
static void __attribute__((noinline)) crunch(void) { for (volatile int i = 0; i < 1000; i++) {} }
static void hog_task(void *arg) { for (;;) crunch(); }

void app_main(void) {
  g_i2c_lock = xSemaphoreCreateMutex();
  g_log_lock = xSemaphoreCreateMutex();
  g_samples = xQueueCreate(8, sizeof(uint32_t));
  int last = portNUM_PROCESSORS - 1;
  xTaskCreatePinnedToCore(beat_task, "beat", 2048, 0, 2, 0, last);
#if SCENARIO == 1
  xTaskCreatePinnedToCore(sensor_task, "sensor", 2048, 0, 3, 0, 0);
  xTaskCreatePinnedToCore(logger_task, "logger", 2048, 0, 3, 0, last);
  xTaskCreate(consumer_task, "consumer", 2048, 0, 4, 0);
#elif SCENARIO == 2
  xTaskCreatePinnedToCore(fault_task, "fault", 3072, 0, 3, 0, last);
#elif SCENARIO == 3
  xTaskCreatePinnedToCore(hog_task, "hog", 2048, 0, 5, 0, last);
#endif
  printf("started\n");
}
