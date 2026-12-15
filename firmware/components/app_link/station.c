// SPDX-License-Identifier: Apache-2.0
// Modified for the Jesnieco source distribution. See the repository NOTICE.
#include "app_link.h"
#include "station.h"

#include <stdlib.h>
#include <string.h>
#include <time.h>

#include "app_config.h"
#include "esp_event.h"
#include "esp_log.h"
#include "esp_netif.h"
#include "esp_netif_sntp.h"
#include "esp_wifi.h"
#include "freertos/FreeRTOS.h"
#include "freertos/event_groups.h"
#include "freertos/task.h"
#include "mbedtls/platform_util.h"

enum {
    HAS_IP = 1u << 0,
    SYNCED = 1u << 1,
    JOIN = 1u << 2,
    START_CLOCK = 1u << 3,
    RETRY_MAX_S = 30,
    JOIN_TIMEOUT_MS = 30000,
    CLOCK_WAIT_MS = 15000,
    CLOCK_POLL_MS = 250,
    MIN_EPOCH = 1735689600, /* 2025-01-01 UTC */
};

/* Boot-lifetime singleton. The event loop signals IP changes; only the STA
 * worker initiates a connection. The SNTP callback runs in the TCP/IP task. */
static struct {
    EventGroupHandle_t events;
    esp_netif_t *sta;
    esp_event_handler_instance_t wifi_handler;
    esp_event_handler_instance_t ip_handler;
} station;

bool app_link_online(void)
{
    return station.events && (xEventGroupGetBits(station.events) & HAS_IP);
}

static void clock_synced(struct timeval *tv)
{
    if (tv && tv->tv_sec >= MIN_EPOCH) {
        xEventGroupSetBits(station.events, SYNCED);
    }
}

esp_err_t app_link_wait_clock(void)
{
    for (unsigned elapsed = 0; elapsed < CLOCK_WAIT_MS; elapsed += CLOCK_POLL_MS) {
        if (!app_link_online()) return APP_LINK_ERR_OFFLINE;
        EventBits_t bits = xEventGroupWaitBits(station.events, SYNCED, pdFALSE, pdFALSE,
                                                pdMS_TO_TICKS(CLOCK_POLL_MS));
        if ((bits & SYNCED) && time(NULL) >= MIN_EPOCH) return ESP_OK;
    }
    return APP_LINK_ERR_CLOCK;
}

static void link_event(void *arg, esp_event_base_t base, int32_t id, void *data)
{
    (void)arg;
    if (base == IP_EVENT && id == IP_EVENT_STA_GOT_IP) {
        ip_event_got_ip_t *event = data;
        if (event && event->esp_netif == station.sta && event->ip_info.ip.addr != 0) {
            xEventGroupSetBits(station.events, HAS_IP | START_CLOCK);
        }
    } else if ((base == WIFI_EVENT && id == WIFI_EVENT_STA_DISCONNECTED) ||
               (base == IP_EVENT && id == IP_EVENT_STA_LOST_IP)) {
        xEventGroupClearBits(station.events, HAS_IP);
        xEventGroupSetBits(station.events, JOIN);
    }
}

static void station_worker(void *arg)
{
    (void)arg;
    unsigned backoff_s = 0;
    for (;;) {
        if (app_link_online()) {
            backoff_s = 0;
            /* Restart only after getting a lease, to avoid DNS pre-DHCP failures. */
            if (esp_netif_sntp_start() != ESP_OK) {
                vTaskDelay(pdMS_TO_TICKS(2000));
                continue;
            }
            xEventGroupWaitBits(station.events, JOIN | START_CLOCK, pdTRUE, pdFALSE, portMAX_DELAY);
            continue;
        }
        if (backoff_s > 0) vTaskDelay(pdMS_TO_TICKS(backoff_s * 1000u));
        xEventGroupClearBits(station.events, JOIN | START_CLOCK);
        if (app_link_online()) continue;
        backoff_s = backoff_s == 0 ? 1 : backoff_s * 2;
        if (backoff_s > RETRY_MAX_S) backoff_s = RETRY_MAX_S;
        if (esp_wifi_connect() != ESP_OK) {
            (void)esp_wifi_disconnect();
            continue;
        }
        EventBits_t bits = xEventGroupWaitBits(station.events, JOIN | START_CLOCK, pdTRUE,
                                                pdFALSE, pdMS_TO_TICKS(JOIN_TIMEOUT_MS));
        if (!(bits & (JOIN | START_CLOCK)) && !app_link_online()) {
            (void)esp_wifi_disconnect();
        }
    }
}

static esp_err_t setup_driver(wifi_config_t *wifi)
{
    /* This macro includes a crypto function table. Keep that transient object
     * on the initialization stack only (the template's main task has 20 KiB). */
    wifi_init_config_t cfg = WIFI_INIT_CONFIG_DEFAULT();
    cfg.nvs_enable = 0;
    esp_err_t err = esp_wifi_init(&cfg);
    if (err != ESP_OK) return err;
    err = esp_wifi_set_storage(WIFI_STORAGE_RAM);
    if (err == ESP_OK) err = esp_wifi_set_mode(WIFI_MODE_STA);
    if (err == ESP_OK) err = esp_wifi_set_config(WIFI_IF_STA, wifi);
    if (err != ESP_OK) (void)esp_wifi_deinit();
    return err;
}

static esp_err_t setup_clock(void)
{
#if CONFIG_LWIP_SNTP_MAX_SERVERS >= 2
    esp_sntp_config_t cfg = ESP_NETIF_SNTP_DEFAULT_CONFIG_MULTIPLE(
        2, ESP_SNTP_SERVER_LIST("ntp.aliyun.com", "pool.ntp.org"));
#else
    esp_sntp_config_t cfg = ESP_NETIF_SNTP_DEFAULT_CONFIG("ntp.aliyun.com");
#endif
    cfg.start = false;
    cfg.wait_for_sync = false;
    cfg.sync_cb = clock_synced;
    return esp_netif_sntp_init(&cfg);
}

static esp_err_t setup_station(wifi_config_t *wifi)
{
    esp_err_t err = esp_netif_init();
    if (err != ESP_OK) return err;
    err = esp_event_loop_create_default();
    if (err != ESP_OK && err != ESP_ERR_INVALID_STATE) return err;
    /* Leave the shared TCP/IP stack and default loop available to ESP-Iris. */
    if (esp_netif_get_handle_from_ifkey("WIFI_STA_DEF")) return ESP_ERR_INVALID_STATE;
    station.events = xEventGroupCreate();
    if (!station.events) return ESP_ERR_NO_MEM;

    esp_netif_config_t cfg = ESP_NETIF_DEFAULT_WIFI_STA();
    station.sta = esp_netif_new(&cfg);
    if (!station.sta) {
        err = ESP_ERR_NO_MEM;
        goto fail_events;
    }
    err = esp_netif_attach_wifi_station(station.sta);
    if (err != ESP_OK) goto fail_netif;
    err = esp_wifi_set_default_wifi_sta_handlers();
    if (err != ESP_OK) goto fail_netif;
    err = setup_driver(wifi);
    if (err != ESP_OK) goto fail_netif;
    err = setup_clock();
    if (err != ESP_OK) goto fail_wifi;

    err = esp_event_handler_instance_register(WIFI_EVENT, WIFI_EVENT_STA_DISCONNECTED,
                                              link_event, NULL, &station.wifi_handler);
    if (err != ESP_OK) goto fail_clock;
    err = esp_event_handler_instance_register(IP_EVENT, ESP_EVENT_ANY_ID,
                                              link_event, NULL, &station.ip_handler);
    if (err != ESP_OK) goto fail_wifi_handler;
    err = esp_wifi_start();
    if (err != ESP_OK) goto fail_ip_handler;
    if (xTaskCreate(station_worker, "jesnieco_sta", 4096, NULL, 4, NULL) == pdPASS) return ESP_OK;
    err = ESP_ERR_NO_MEM;
    (void)esp_wifi_stop();
fail_ip_handler:
    (void)esp_event_handler_instance_unregister(IP_EVENT, ESP_EVENT_ANY_ID, station.ip_handler);
fail_wifi_handler:
    (void)esp_event_handler_instance_unregister(WIFI_EVENT, WIFI_EVENT_STA_DISCONNECTED,
                                                station.wifi_handler);
fail_clock:
    esp_netif_sntp_deinit();
fail_wifi:
    (void)esp_wifi_deinit();
fail_netif:
    esp_netif_destroy_default_wifi(station.sta);
    station.sta = NULL;
fail_events:
    vEventGroupDelete(station.events);
    station.events = NULL;
    return err;
}

esp_err_t app_link_init(void)
{
    if (station.events) return ESP_ERR_INVALID_STATE;
    /* IDF debug traces can print request headers; Wi-Fi info traces can print SSIDs. */
    esp_log_level_set("HTTP_CLIENT", ESP_LOG_WARN);
    esp_log_level_set("wifi", ESP_LOG_NONE);
    if (esp_log_level_get("wifi") != ESP_LOG_NONE) return ESP_ERR_INVALID_STATE;
    app_config_wifi_t shared = {0};
    esp_err_t err = app_config_load_wifi(&shared);
    if (err != ESP_OK) return err; /* app_config clears the pair on failure. */
    wifi_config_t *wifi = calloc(1, sizeof(*wifi));
    if (wifi) {
        memcpy(wifi->sta.ssid, shared.ssid, strlen(shared.ssid));
        memcpy(wifi->sta.password, shared.password, strlen(shared.password));
        if (shared.password[0]) wifi->sta.threshold.authmode = WIFI_AUTH_WPA2_PSK;
    }
    mbedtls_platform_zeroize(&shared, sizeof(shared));
    if (!wifi) return ESP_ERR_NO_MEM;
    err = setup_station(wifi);
    mbedtls_platform_zeroize(wifi, sizeof(*wifi));
    free(wifi);
    return err;
}
