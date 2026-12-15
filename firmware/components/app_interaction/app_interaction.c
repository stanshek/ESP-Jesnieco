// SPDX-License-Identifier: Apache-2.0
#include "app_interaction.h"

#include <string.h>
#include "esp_log.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "mosaico_module_interact.h"
#include "mosaico_module_mgr.h"

enum {
    SAMPLE_MS = 30,
    MAX_READ_FAILURES = 3,
    RIGHT_DISCOVERY_MS = 1500,
    LEFT_DISCOVERY_MS = 300, // Both slots have already been scanned together.
    WORKER_STACK_BYTES = 6144,
    WORKER_PRIORITY = tskIDLE_PRIORITY + 1,
};

static const char *const TAG = "interaction";
_Static_assert(MOSAICO_INTERACT_LED_COUNT == 6, "Unexpected interaction board");
_Static_assert(sizeof(((app_hello_lights_t *)0)->rgb) == MOSAICO_INTERACT_LED_COUNT * 3,
               "UI must provide one RGB triplet per LED");

static bool slot_active(mosaico_module_mgr_slot_t slot)
{
    // The manager supplies a cached snapshot. No I2C transaction per sample.
    mosaico_module_mgr_info_t info;
    return mosaico_module_mgr_get_info(slot, &info) == ESP_OK &&
           info.owner_state == MOSAICO_MODULE_OWNER_CLAIMED &&
           info.presence == MOSAICO_MODULE_PRESENCE_PRESENT &&
           info.descriptor_state == MOSAICO_MODULE_DESCRIPTOR_VALID &&
           info.eeprom.board_type == MOSAICO_BOARD_TYPE_INTERACT;
}

static esp_err_t write_frame(mosaico_interact_handle_t board, bool right,
                             const app_hello_lights_t *frame)
{
    // UI order is top to bottom, then upper/lower pads. The BSP uses PCB
    // indices. On the right the strip is reversed, on the left LED5 is upper.
    static const uint8_t left_order[] = {0, 1, 2, 3, 5, 4};
    static const uint8_t right_order[] = {3, 2, 1, 0, 4, 5};
    const uint8_t *order = right ? right_order : left_order;
    mosaico_interact_rgb_t pixels[MOSAICO_INTERACT_LED_COUNT];
    for (size_t i = 0; i < MOSAICO_INTERACT_LED_COUNT; ++i) {
        const uint8_t *rgb = frame->rgb[i];
        pixels[order[i]] = (mosaico_interact_rgb_t){.r = rgb[0], .g = rgb[1], .b = rgb[2]};
    }
    return mosaico_interact_led_write(board, pixels, MOSAICO_INTERACT_LED_COUNT);
}

static esp_err_t sample_board(app_hello_handle_t ui, mosaico_interact_handle_t board,
                              mosaico_module_mgr_slot_t slot)
{
    const bool right = slot == MOSAICO_MODULE_MGR_SLOT_RIGHT;
    app_hello_lights_t previous = {0}; // BSP clears the strip when opening.
    unsigned failures = 0;
    while (slot_active(slot)) {
        mosaico_interact_inputs_t raw;
        esp_err_t err = mosaico_interact_read_inputs(board, &raw);
        if (err != ESP_OK) {
            if (++failures >= MAX_READ_FAILURES) {
                return err;
            }
        } else {
            failures = 0;
            // The BSP remaps GPIOs but retains PCB KEY_L/KEY_R names.
            // With USB down, KEY_R is upper on the right and lower on the left.
            const app_hello_environment_t input = {
                .present = true,
                .motion = raw.motion_detected,
                .upper = right ? raw.right_pressed : raw.left_pressed,
                .lower = right ? raw.left_pressed : raw.right_pressed,
                .light = raw.light_level, // BSP corrects S31 ADC polarity.
            };
            app_hello_lights_t frame = {0};
            app_hello_environment(ui, &input, &frame);
            if (memcmp(frame.rgb, previous.rgb, sizeof(frame.rgb)) != 0) {
                err = write_frame(board, right, &frame);
                if (err != ESP_OK) {
                    return err;
                }
                previous = frame;
            }
        }
        vTaskDelay(pdMS_TO_TICKS(SAMPLE_MS));
    }
    return ESP_ERR_NOT_FOUND;
}

static void interaction_task(void *arg)
{
    app_hello_handle_t ui = arg;
    mosaico_interact_handle_t board = NULL;
    mosaico_interact_config_t config = MOSAICO_INTERACT_DEFAULT_CONFIG();
    config.slot = MOSAICO_MODULE_MGR_SLOT_RIGHT;
    config.discovery_timeout_ms = RIGHT_DISCOVERY_MS;
    config.led_brightness = UINT8_MAX; // app_hello applies the brightness cap.
    esp_err_t err = mosaico_interact_open(&config, &board);
    if (!board && (err == ESP_ERR_TIMEOUT || err == ESP_ERR_NOT_FOUND)) {
        config.slot = MOSAICO_MODULE_MGR_SLOT_LEFT;
        config.discovery_timeout_ms = LEFT_DISCOVERY_MS;
        err = mosaico_interact_open(&config, &board);
    }
    if (err == ESP_OK) {
        err = sample_board(ui, board, config.slot);
        const app_hello_environment_t absent = {0};
        app_hello_lights_t unused = {0};
        app_hello_environment(ui, &absent, &unused);
        ESP_LOGW(TAG, "Board stopped (%s)", esp_err_to_name(err));
    } else if (err != ESP_ERR_TIMEOUT && err != ESP_ERR_NOT_FOUND) {
        ESP_LOGW(TAG, "Board unavailable (%s)", esp_err_to_name(err));
    }

    // A failed open can still return a handle if the BSP needs a cleanup retry.
    // Close clears the strip before releasing the slot, even after write failure.
    if (board) {
        err = mosaico_interact_close(board);
        if (err != ESP_OK) {
            ESP_LOGW(TAG, "Board release failed (%s)", esp_err_to_name(err));
        }
    }
    // The on-demand camera shares the manager. Release only our own slot.
    vTaskDelete(NULL);
}

esp_err_t app_interaction_start(app_hello_handle_t ui)
{
    if (!ui) {
        return ESP_ERR_INVALID_ARG;
    }
    return xTaskCreate(interaction_task, "interaction", WORKER_STACK_BYTES, ui,
                       WORKER_PRIORITY, NULL) == pdPASS ? ESP_OK : ESP_ERR_NO_MEM;
}
