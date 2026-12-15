// SPDX-License-Identifier: Apache-2.0
// Run the adapter synchronously, replacing hardware calls and the UI mailbox.
#include <assert.h>
#include <stdio.h>
#include "app_interaction.h"
#include "esp_log.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "mosaico_module_interact.h"

static struct app_hello { int marker; } ui;
static struct mosaico_interact_t { int marker; } board;
typedef enum {
    NO_BOARD, RIGHT, LEFT, ADC_FAILED, ADC_RECOVERS, LED_FAILED,
    REMOVED, WRONG_TYPE, OPEN_FAILED, TASK_FAILED
} scenario_t;

static struct run_state {
    scenario_t scenario;
    int probes, reads, published, lost, writes, closes, shutdowns, exits, delays, warnings;
} run;

void mock_warning(const char *tag, const char *message, const char *reason)
{
    assert(tag && message && reason);
    ++run.warnings;
}

void vTaskDelay(int ticks)
{
    assert(ticks == 30);
    ++run.delays;
    assert(run.delays <= 5);
}

void vTaskDelete(void *task)
{
    assert(!task && run.shutdowns == 0);
    ++run.exits;
}

int xTaskCreate(void (*entry)(void *), const char *name, int bytes, void *arg, int priority, void *handle)
{
    assert(name && bytes >= 4096 && arg == &ui && priority == 1 && !handle);
    if (run.scenario == TASK_FAILED) return 0;
    entry(arg);
    return pdPASS;
}

esp_err_t mosaico_interact_open(const mosaico_interact_config_t *config, mosaico_interact_handle_t *out)
{
    assert(config->button_mode == MOSAICO_INTERACT_BUTTON_MODE_AUTO && config->led_brightness == 255);
    assert(!*out && config->discovery_timeout_ms > 0 && config->discovery_timeout_ms <= 1500);
    assert(config->slot == (run.probes ? MOSAICO_MODULE_MGR_SLOT_LEFT : MOSAICO_MODULE_MGR_SLOT_RIGHT));
    ++run.probes;
    assert(run.probes <= 2);
    if (run.scenario == NO_BOARD || (run.scenario == LEFT && run.probes == 1)) return ESP_ERR_TIMEOUT;
    *out = &board; // Even a failed open can return a handle requiring cleanup.
    return run.scenario == OPEN_FAILED ? ESP_FAIL : ESP_OK;
}

esp_err_t mosaico_module_mgr_get_info(mosaico_module_mgr_slot_t slot, mosaico_module_mgr_info_t *info)
{
    assert(slot == (run.scenario == LEFT ? MOSAICO_MODULE_MGR_SLOT_LEFT : MOSAICO_MODULE_MGR_SLOT_RIGHT));
    const bool gone = run.scenario == REMOVED || run.reads >= 5;
    *info = (mosaico_module_mgr_info_t){
        .presence = gone ? MOSAICO_MODULE_PRESENCE_ABSENT : MOSAICO_MODULE_PRESENCE_PRESENT,
        .owner_state = MOSAICO_MODULE_OWNER_CLAIMED,
        .descriptor_state = MOSAICO_MODULE_DESCRIPTOR_VALID,
        .eeprom.board_type = run.scenario == WRONG_TYPE ? MOSAICO_BOARD_TYPE_CAMERA : MOSAICO_BOARD_TYPE_INTERACT,
    };
    return ESP_OK;
}

esp_err_t mosaico_interact_read_inputs(mosaico_interact_handle_t handle, mosaico_interact_inputs_t *inputs)
{
    assert(handle == &board);
    ++run.reads;
    // A success between two pairs of ADC timeouts must reset the failure streak.
    if ((run.scenario == ADC_FAILED && run.reads > 1) ||
        (run.scenario == ADC_RECOVERS && run.reads != 3)) return ESP_ERR_TIMEOUT;
    *inputs = (mosaico_interact_inputs_t){
        .left_pressed = run.reads == 1,
        .right_pressed = run.reads == 2,
        .light_level = (uint8_t)(run.reads * 20),
        .motion_detected = run.reads > 2,
    };
    return ESP_OK;
}

void app_hello_environment(app_hello_handle_t handle, const app_hello_environment_t *in,
                           app_hello_lights_t *out)
{
    assert(handle == &ui && out && !run.closes);
    if (!in->present) {
        assert(!in->motion && !in->upper && !in->lower && !in->light);
        ++run.lost;
        return;
    }
    ++run.published;
    assert(in->upper == (run.reads == (run.scenario == LEFT ? 1 : 2)));
    assert(in->lower == (run.reads == (run.scenario == LEFT ? 2 : 1)));
    assert(in->light == run.reads * 20 && in->motion == (run.reads > 2));
    // Three identical color frames, then two black frames. Expect only two writes.
    for (int led = 0; led < 6; ++led) {
        for (int channel = 0; channel < 3; ++channel) {
            out->rgb[led][channel] = run.reads <= 3 ? (uint8_t)(led + 1 + 7 * channel) : 0;
        }
    }
}

esp_err_t mosaico_interact_led_write(mosaico_interact_handle_t handle, const mosaico_interact_rgb_t *pixels,
                                      size_t count)
{
    assert(handle == &board && count == 6);
    ++run.writes;
    const uint8_t left[] = {1, 2, 3, 4, 6, 5}, right[] = {4, 3, 2, 1, 5, 6};
    for (size_t i = 0; i < count; ++i) {
        int value = run.scenario == LEFT ? left[i] : right[i];
        if (run.reads <= 3) {
            assert(run.writes == 1);
            assert(pixels[i].r == value && pixels[i].g == value + 7 && pixels[i].b == value + 14);
        } else {
            assert(run.reads == 4 && run.writes == 2);
            assert(!pixels[i].r && !pixels[i].g && !pixels[i].b);
        }
    }
    return run.scenario == LED_FAILED ? ESP_FAIL : ESP_OK;
}

esp_err_t mosaico_interact_close(mosaico_interact_handle_t handle)
{
    assert(handle == &board && !run.shutdowns);
    ++run.closes;
    return ESP_OK;
}

esp_err_t mosaico_module_mgr_deinit(void)
{
    ++run.shutdowns;
    return ESP_OK;
}

static void check(scenario_t scenario, int reads, int published, int writes)
{
    run = (struct run_state){.scenario = scenario};
    assert(app_interaction_start(&ui) == ESP_OK);
    assert(run.probes == (scenario == LEFT || scenario == NO_BOARD ? 2 : 1));
    assert(run.reads == reads && run.published == published && run.writes == writes);
    assert(run.lost == (scenario != NO_BOARD && scenario != OPEN_FAILED));
    // Even a missing or failed board must leave the manager available for a camera.
    assert(run.closes == (scenario != NO_BOARD) && run.shutdowns == 0 && run.exits == 1);
    if (scenario == NO_BOARD) assert(!run.warnings && !run.delays);
}

int main(void)
{
    run.scenario = TASK_FAILED;
    assert(app_interaction_start(NULL) == ESP_ERR_INVALID_ARG);
    assert(app_interaction_start(&ui) == ESP_ERR_NO_MEM);
    assert(!run.probes);
    check(NO_BOARD, 0, 0, 0);
    check(RIGHT, 5, 5, 2);
    check(LEFT, 5, 5, 2);
    check(ADC_FAILED, 4, 1, 1);
    check(ADC_RECOVERS, 5, 1, 1);
    check(LED_FAILED, 1, 1, 1);
    check(REMOVED, 0, 0, 0);
    check(WRONG_TYPE, 0, 0, 0);
    check(OPEN_FAILED, 0, 0, 0);
    puts("11 interaction adapter checks passed (mock hardware)");
    return 0;
}
