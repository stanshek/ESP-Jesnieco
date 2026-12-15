idf_component_register(SRCS "app_link.c" "station.c" "ima_voice.c"
    INCLUDE_DIRS "include"
    REQUIRES esp_common app_usage
    PRIV_REQUIRES app_config esp_wifi esp_netif esp_event esp_timer
        esp_http_client freertos log mbedtls nvs_flash)
