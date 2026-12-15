// SPDX-License-Identifier: Apache-2.0
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "esp_err.h"

#ifdef __cplusplus
extern "C" {
#endif

/** Initialize the board's half-duplex audio path once before recording or playback. */
esp_err_t app_voice_init(void);

/** Capture 16 kHz mono S16 PCM until held() is false or capacity_samples is reached.
 * Call on a worker. On success, *samples is the number captured (possibly zero). */
esp_err_t app_voice_record(int16_t *pcm, size_t capacity_samples, size_t *samples, bool (*held)(void));

/** Play 16 kHz mono S16 PCM. An optional cancelled() callback stops playback
 * on its first true result. Successful interruption returns ESP_OK. */
esp_err_t app_voice_play(const int16_t *pcm, size_t samples, bool (*cancelled)(void));

#ifdef __cplusplus
}
#endif
