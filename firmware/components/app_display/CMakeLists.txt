idf_component_register(SRCS "app_display.c" "panel_io.c"
    INCLUDE_DIRS "include"
    REQUIRES esp-gsp
    PRIV_REQUIRES esp-mosaico-bsp esp_lcd esp_display_present log)
# The board package creates the LCD IO internally with a fixed queue depth.
target_link_options(${COMPONENT_LIB} INTERFACE
    "-Wl,--wrap=esp_lcd_new_panel_io_spi"
    "-Wl,-u,__wrap_esp_lcd_new_panel_io_spi")
