idf_component_register(SRCS "app_camera.c"
    INCLUDE_DIRS "include"
    REQUIRES esp_common
    PRIV_REQUIRES mosaico_module_camera esp_driver_jpeg mbedtls)
