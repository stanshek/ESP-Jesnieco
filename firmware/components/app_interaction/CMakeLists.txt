idf_component_register(SRCS "app_interaction.c"
    INCLUDE_DIRS "include"
    REQUIRES app_hello esp_common
    PRIV_REQUIRES freertos log mosaico_module_interact mosaico_module_mgr)
