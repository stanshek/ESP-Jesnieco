// SPDX-License-Identifier: Apache-2.0
#include "mock_sdk.h"
#include <assert.h>

typedef esp_lcd_panel_io_spi_config_t config_t;
static const config_t *original;
static esp_lcd_panel_io_handle_t handle;
static int host, result, calls;
static size_t depth;

static bool done(void) { return true; }

static void check_fields(const config_t *a, const config_t *b)
{
#define SAME(f) assert(a->f == b->f)
    SAME(cs_gpio_num); SAME(dc_gpio_num); SAME(spi_mode); SAME(pclk_hz);
    SAME(on_color_trans_done); SAME(user_ctx); SAME(lcd_cmd_bits); SAME(lcd_param_bits);
    SAME(cs_ena_pretrans); SAME(cs_ena_posttrans);
    SAME(flags.dc_high_on_cmd); SAME(flags.dc_low_on_data); SAME(flags.dc_low_on_param);
    SAME(flags.octal_mode); SAME(flags.quad_mode); SAME(flags.sio_mode);
    SAME(flags.psram_dma_direct); SAME(flags.lsb_first); SAME(flags.cs_high_active);
#undef SAME
}

esp_err_t __real_esp_lcd_new_panel_io_spi(int bus, const config_t *cfg,
                                          esp_lcd_panel_io_handle_t *out)
{
    assert(++calls == 1 && bus == host);
    if (!original) {
        assert(!cfg && out == &handle);
        return ESP_ERR_INVALID_ARG;
    }
    assert(cfg && cfg->trans_queue_depth == depth);
    assert((cfg == original) == (original->trans_queue_depth == depth));
    check_fields(cfg, original);
    if (result == ESP_ERR_INVALID_ARG) assert(!out);
    else assert(out == &handle);
    if (result == ESP_OK) *out = &calls;
    return result;
}

static void check(int bus, config_t cfg, size_t expected_depth, int status)
{
    const config_t before = cfg;
    original = &cfg;
    host = bus;
    depth = expected_depth;
    result = status;
    calls = 0;
    handle = NULL;
    assert(__wrap_esp_lcd_new_panel_io_spi(bus, &cfg, &handle) == status);
    assert(calls == 1 && handle == (status == ESP_OK ? &calls : NULL));
    assert(cfg.trans_queue_depth == before.trans_queue_depth);
    check_fields(&cfg, &before);
    original = NULL;
}

int main(void)
{
    const int lcd = BSP_LCD_SPI_HOST;
    config_t cfg = {
        .cs_gpio_num = BSP_LCD_CS, .dc_gpio_num = -1, .spi_mode = 3, .pclk_hz = 80000000,
        .trans_queue_depth = 10, .on_color_trans_done = done, .user_ctx = &calls,
        .lcd_cmd_bits = 32, .lcd_param_bits = 8, .cs_ena_pretrans = 1, .cs_ena_posttrans = 2,
        .flags = {.quad_mode = true, .lsb_first = true, .dc_high_on_cmd = true},
    };
    check(lcd, cfg, 2, ESP_OK);
    check(lcd, cfg, 2, -17);
    check(lcd + 1, cfg, 10, ESP_OK);
    cfg.cs_gpio_num++;
    check(lcd, cfg, 10, ESP_OK);
    cfg.cs_gpio_num--;
    cfg.flags.quad_mode = false;
    check(lcd, cfg, 10, ESP_OK);
    cfg.flags.quad_mode = cfg.flags.psram_dma_direct = true;
    check(lcd, cfg, 10, ESP_OK);
    cfg.flags.psram_dma_direct = false;
    for (size_t n = 0; n <= 3; ++n) {
        cfg.trans_queue_depth = n;
        check(lcd, cfg, n == 3 ? 2 : n, ESP_OK);
    }
    calls = 0;
    assert(__wrap_esp_lcd_new_panel_io_spi(lcd, NULL, &handle) == ESP_ERR_INVALID_ARG);
    assert(calls == 1);
    calls = 0;
    original = &cfg;
    result = ESP_ERR_INVALID_ARG;
    depth = 2;
    assert(__wrap_esp_lcd_new_panel_io_spi(lcd, &cfg, NULL) == ESP_ERR_INVALID_ARG);
    assert(calls == 1);
    puts("PASS CO5300 SPI queue bound, untouched peers, preserved settings and error propagation");
}
