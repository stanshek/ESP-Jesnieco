// SPDX-License-Identifier: Apache-2.0
#include "bsp/esp_mosaico.h"
#include "esp_lcd_io_spi.h"
#include "esp_log.h"

esp_err_t __real_esp_lcd_new_panel_io_spi(esp_lcd_spi_bus_handle_t bus,
                                         const esp_lcd_panel_io_spi_config_t *config,
                                         esp_lcd_panel_io_handle_t *io);

/* The BSP sends a PSRAM frame through internal DMA bounce buffers. Each
 * queued chunk keeps about 8 KiB until the SPI driver reclaims the result.
 * Keep one chunk in flight and one queued, with the original TE completion. */
esp_err_t __wrap_esp_lcd_new_panel_io_spi(esp_lcd_spi_bus_handle_t bus,
                                         const esp_lcd_panel_io_spi_config_t *config,
                                         esp_lcd_panel_io_handle_t *io)
{
    if (config && bus == (esp_lcd_spi_bus_handle_t)BSP_LCD_SPI_HOST &&
        config->cs_gpio_num == BSP_LCD_CS && config->flags.quad_mode &&
        !config->flags.psram_dma_direct && config->trans_queue_depth > 2) {
        esp_lcd_panel_io_spi_config_t panel = *config;
        panel.trans_queue_depth = 2;
        ESP_LOGI("app_display", "CO5300 DMA queue depth 2");
        return __real_esp_lcd_new_panel_io_spi(bus, &panel, io);
    }
    return __real_esp_lcd_new_panel_io_spi(bus, config, io);
}
