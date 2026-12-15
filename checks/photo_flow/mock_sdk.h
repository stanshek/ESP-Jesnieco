// SPDX-License-Identifier: Apache-2.0
#pragma once
#include <assert.h>
#include <string.h>
#include "esp_err.h"

// Only declarations for unrelated startup, enrollment and PIN motor code.
typedef void *esp_timer_handle_t, *SemaphoreHandle_t;
typedef struct { void (*callback)(void *); const char *name; } esp_timer_create_args_t;
typedef struct { const uint8_t *payload; size_t payload_size; unsigned method_id; } esp_iris_rpc_request_t;
typedef struct { uint64_t pin_bit_mask; int mode, pull_up_en, pull_down_en, intr_type; } gpio_config_t;
typedef int nvs_handle_t;
enum { GPIO_MODE_INPUT, GPIO_PULLUP_ENABLE, GPIO_PULLDOWN_DISABLE, GPIO_INTR_DISABLE,
       BSP_BUTTON_AI_GPIO, NVS_READWRITE, MALLOC_CAP_SPIRAM, MALLOC_CAP_8BIT, pdTRUE, portMAX_DELAY,
       MALLOC_CAP_INTERNAL };
size_t heap_caps_get_largest_free_block(int);
#define ESP_ERROR_CHECK_WITHOUT_ABORT(expr) ((void)(expr))
#define mbedtls_platform_zeroize(p, n) memset(p, 0, n)
int bsp_motor_init(void);
int bsp_motor_set(bool);
int bsp_motor_set_strength(int);
int esp_timer_start_once(esp_timer_handle_t, int);
int esp_timer_create(const esp_timer_create_args_t *, esp_timer_handle_t *);
int esp_iris_rpc_register(int, unsigned, int (*)(const esp_iris_rpc_request_t *, uint8_t *,
                                               size_t, size_t *, void *), void *);
int gpio_config(const gpio_config_t *);
int nvs_open(const char *, int, nvs_handle_t *);
int nvs_set_blob(nvs_handle_t, const char *, const void *, size_t);
int nvs_commit(nvs_handle_t);
void nvs_close(nvs_handle_t);
void *heap_caps_malloc(size_t, int);
SemaphoreHandle_t xSemaphoreCreateMutex(void);
int xSemaphoreTake(SemaphoreHandle_t, int);
void xSemaphoreGive(SemaphoreHandle_t);
int64_t esp_timer_get_time(void);
void esp_fill_random(void *, size_t);
int gpio_get_level(int);
