idf_component_register(SRCS "assistant.c"
    INCLUDE_DIRS "include"
    REQUIRES app_hello esp_common
    PRIV_REQUIRES app_link app_voice app_camera esp-mosaico-bsp esp_driver_gpio esp_iris
        esp_timer esp_hw_support freertos heap mbedtls nvs_flash
    EMBED_FILES "selftest.pcm")
