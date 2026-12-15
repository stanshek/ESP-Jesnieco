// SPDX-License-Identifier: Apache-2.0
#pragma once
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define CONFIG_MBEDTLS_CERTIFICATE_BUNDLE 1
#define CONFIG_MBEDTLS_HAVE_TIME_DATE 1
#define CONFIG_ESP_HTTP_CLIENT_ENABLE_HTTPS 1
typedef int esp_err_t;
enum {
    ESP_OK, ESP_ERR_INVALID_ARG, ESP_ERR_INVALID_STATE, ESP_ERR_INVALID_SIZE, ESP_ERR_INVALID_RESPONSE,
    ESP_ERR_NO_MEM, ESP_ERR_NVS_NOT_FOUND, ESP_ERR_TIMEOUT, ESP_ERR_HTTP_EAGAIN,
    NVS_READONLY, HTTP_METHOD_POST, HTTP_TRANSPORT_OVER_SSL, ESP_LOG_INFO, WIFI_PS_NONE,
};
#define ESP_LOGI(tag, ...) do { if (0) printf(__VA_ARGS__); } while (0)
#define esp_log_level_get(tag) ESP_LOG_INFO
int64_t esp_timer_get_time(void);
void *heap_caps_malloc(size_t size, unsigned flags);
#define mbedtls_platform_zeroize(p, n) memset(p, 0, n)
#define MALLOC_CAP_SPIRAM (1u << 10)
#define MALLOC_CAP_8BIT (1u << 2)
#define CONFIG_FREERTOS_TASK_CREATE_ALLOW_EXT_MEM 1
#define CONFIG_FREERTOS_SUPPORT_STATIC_ALLOCATION 1
#define pdTRUE 1
#define pdPASS 1
#define portMAX_DELAY UINT32_MAX
typedef struct {
    uint8_t *item;
    bool full;
} StaticQueue_t;
typedef StaticQueue_t *QueueHandle_t;
QueueHandle_t xQueueCreateStatic(unsigned length, size_t bytes, uint8_t *item, StaticQueue_t *storage);
int xQueueSend(QueueHandle_t queue, const void *src, uint32_t timeout);
int xQueueReceive(QueueHandle_t queue, void *dst, uint32_t timeout);
int xTaskCreateWithCaps(void (*fn)(void *), const char *name, int stack, void *ctx,
                        int priority, void *task, unsigned caps);

typedef int nvs_handle_t;
#define nvs_open(name, mode, handle) (*(handle) = 1, ESP_OK)
#define nvs_close(handle) ((void)(handle))
esp_err_t nvs_get_blob(nvs_handle_t handle, const char *name, void *data, size_t *size);
typedef int wifi_ps_type_t;
extern wifi_ps_type_t power_save;
#define esp_wifi_get_ps(ps) (*(ps) = power_save, ESP_OK)
#define esp_wifi_set_ps(ps) (power_save = (ps), ESP_OK)

typedef struct {
    const char *url;
    int method, timeout_ms, transport_type, max_authorization_retries, buffer_size, buffer_size_tx;
    bool disable_auto_redirect;
    void (*crt_bundle_attach)(void);
} esp_http_client_config_t;
typedef struct http_mock *esp_http_client_handle_t;
void esp_crt_bundle_attach(void);
esp_http_client_handle_t esp_http_client_init(const esp_http_client_config_t *cfg);
esp_err_t esp_http_client_set_header(esp_http_client_handle_t, const char *, const char *);
esp_err_t esp_http_client_get_header(esp_http_client_handle_t, const char *, char **);
esp_err_t esp_http_client_set_timeout_ms(esp_http_client_handle_t, int);
esp_err_t esp_http_client_open(esp_http_client_handle_t, int);
int esp_http_client_write(esp_http_client_handle_t, const char *, int);
int64_t esp_http_client_fetch_headers(esp_http_client_handle_t);
int esp_http_client_get_status_code(esp_http_client_handle_t);
int esp_http_client_read(esp_http_client_handle_t, char *, int);
bool esp_http_client_is_complete_data_received(esp_http_client_handle_t);
esp_err_t esp_http_client_cleanup(esp_http_client_handle_t);
