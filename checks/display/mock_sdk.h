// SPDX-License-Identifier: Apache-2.0
#pragma once
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>

enum { BSP_LCD_SPI_HOST = 1, BSP_LCD_CS = 50, ESP_OK = 0, ESP_ERR_INVALID_ARG = 258 };
#define ESP_LOGI(tag, ...) do { (void)(tag); if (0) printf(__VA_ARGS__); } while (0)
typedef int esp_err_t;
typedef int esp_lcd_spi_bus_handle_t;
typedef void *esp_lcd_panel_io_handle_t;
typedef struct {
    int cs_gpio_num, dc_gpio_num, spi_mode;
    unsigned pclk_hz;
    size_t trans_queue_depth;
    bool (*on_color_trans_done)(void);
    void *user_ctx;
    int lcd_cmd_bits, lcd_param_bits;
    uint8_t cs_ena_pretrans, cs_ena_posttrans;
    struct {
        unsigned dc_high_on_cmd:1, dc_low_on_data:1, dc_low_on_param:1, octal_mode:1,
                 quad_mode:1, sio_mode:1, psram_dma_direct:1, lsb_first:1, cs_high_active:1;
    } flags;
} esp_lcd_panel_io_spi_config_t;

esp_err_t __wrap_esp_lcd_new_panel_io_spi(esp_lcd_spi_bus_handle_t,
    const esp_lcd_panel_io_spi_config_t *, esp_lcd_panel_io_handle_t *);
