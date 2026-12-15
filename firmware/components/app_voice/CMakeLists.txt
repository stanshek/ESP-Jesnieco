idf_component_register(SRCS "app_voice.c"
    INCLUDE_DIRS "include"
    REQUIRES esp_common
    PRIV_REQUIRES esp-mosaico-bsp esp_codec_dev mbedtls)
