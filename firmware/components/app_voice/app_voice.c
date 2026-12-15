// SPDX-License-Identifier: Apache-2.0
#include "app_voice.h"

#include <stdatomic.h>
#include <string.h>

#include "bsp/audio.h"
#include "esp_codec_dev.h"
#include "mbedtls/platform_util.h"

enum {
    SAMPLE_RATE_HZ = 16000,
    FRAME_SAMPLES = SAMPLE_RATE_HZ / 50, /* 20 ms */
    WARMUP_FRAMES = 2,
    DRAIN_FRAMES = 6,
    SPEAKER_VOLUME = 50,
};

static const float MIC_GAIN_DB = 24.0f;

/* Both BSP handles drive one ES8311. Only the owner may reconfigure it or
 * touch the reusable internal-RAM frame, including during error cleanup. */
static struct {
    atomic_flag busy;
    esp_codec_dev_handle_t mic;
    esp_codec_dev_handle_t speaker;
    int16_t frame[FRAME_SAMPLES];
} s_voice = {.busy = ATOMIC_FLAG_INIT};

static bool acquire(void)
{
    return !atomic_flag_test_and_set(&s_voice.busy);
}

static void release(void)
{
    mbedtls_platform_zeroize(s_voice.frame, sizeof(s_voice.frame));
    atomic_flag_clear(&s_voice.busy);
}

esp_err_t app_voice_init(void)
{
    if (!acquire()) {
        return ESP_ERR_INVALID_STATE;
    }
    /* The BSP owns these cached handles, including after partial init. */
    s_voice.mic = bsp_audio_codec_microphone_init();
    s_voice.speaker = s_voice.mic ? bsp_audio_codec_speaker_init() : NULL;
    const bool ready = s_voice.mic && s_voice.speaker;
    release();
    return ready ? ESP_OK : ESP_FAIL;
}

static esp_err_t open_codec(esp_codec_dev_handle_t codec)
{
    esp_codec_dev_sample_info_t fmt = {
        .sample_rate = SAMPLE_RATE_HZ,
        .bits_per_sample = 16,
        .channel = 1,
    };
    return esp_codec_dev_open(codec, &fmt) == ESP_CODEC_DEV_OK ? ESP_OK : ESP_FAIL;
}

/* Even a failed open can have enabled the I2S channels. Always attempt close. */
static esp_err_t close_codec(esp_codec_dev_handle_t codec, esp_err_t result)
{
    if (esp_codec_dev_close(codec) != ESP_CODEC_DEV_OK) {
        return ESP_FAIL;
    }
    return result;
}

static size_t frame_size(size_t remaining)
{
    return remaining < FRAME_SAMPLES ? remaining : FRAME_SAMPLES;
}

esp_err_t app_voice_record(int16_t *pcm, size_t capacity_samples, size_t *samples, bool (*held)(void))
{
    if (!samples) {
        return ESP_ERR_INVALID_ARG;
    }
    *samples = 0;
    if (!pcm || !held || !capacity_samples || capacity_samples > SIZE_MAX / sizeof(*pcm)) {
        return ESP_ERR_INVALID_ARG;
    }
    if (!acquire()) {
        return ESP_ERR_INVALID_STATE;
    }
    if (!s_voice.mic || !s_voice.speaker) {
        release();
        return ESP_ERR_INVALID_STATE;
    }
    if (!held()) {
        release();
        return ESP_OK;
    }

    esp_err_t result = open_codec(s_voice.mic);
    if (result == ESP_OK && esp_codec_dev_set_in_gain(s_voice.mic, MIC_GAIN_DB) != ESP_CODEC_DEV_OK) {
        result = ESP_FAIL;
    }
    unsigned warmup = WARMUP_FRAMES;
    size_t captured = 0;
    while (result == ESP_OK && captured < capacity_samples && held()) {
        const size_t count = warmup ? FRAME_SAMPLES : frame_size(capacity_samples - captured);
        const size_t bytes = count * sizeof(*pcm);
        if (esp_codec_dev_read(s_voice.mic, s_voice.frame, (int)bytes) != ESP_CODEC_DEV_OK) {
            result = ESP_FAIL;
            break;
        }
        if (warmup) {
            --warmup;
            continue;
        }
        memcpy(pcm + captured, s_voice.frame, bytes);
        captured += count;
    }
    result = close_codec(s_voice.mic, result);
    if (result == ESP_OK) {
        *samples = captured;
    } else if (captured) {
        mbedtls_platform_zeroize(pcm, captured * sizeof(*pcm));
    }
    release();
    return result;
}

esp_err_t app_voice_play(const int16_t *pcm, size_t samples, bool (*cancelled)(void))
{
    if (!pcm || !samples || samples > SIZE_MAX / sizeof(*pcm)) {
        return ESP_ERR_INVALID_ARG;
    }
    if (!acquire()) {
        return ESP_ERR_INVALID_STATE;
    }
    if (!s_voice.mic || !s_voice.speaker) {
        release();
        return ESP_ERR_INVALID_STATE;
    }

    if (cancelled && cancelled()) {
        release();
        return ESP_OK;
    }

    esp_err_t result = open_codec(s_voice.speaker);
    const bool opened = result == ESP_OK;
    if (opened && (esp_codec_dev_set_out_vol(s_voice.speaker, SPEAKER_VOLUME) != ESP_CODEC_DEV_OK ||
                   esp_codec_dev_set_out_mute(s_voice.speaker, false) != ESP_CODEC_DEV_OK)) {
        result = ESP_FAIL;
    }
    size_t position = 0;
    bool interrupted = false;
    while (result == ESP_OK && position < samples) {
        if (cancelled && cancelled()) {
            interrupted = true;
            break;
        }
        const size_t count = frame_size(samples - position);
        const size_t bytes = count * sizeof(*pcm);
        /* Software volume control may modify the codec's input in place. */
        memcpy(s_voice.frame, pcm + position, bytes);
        if (esp_codec_dev_write(s_voice.speaker, s_voice.frame, (int)bytes) != ESP_CODEC_DEV_OK) {
            result = ESP_FAIL;
            break;
        }
        position += count;
    }
    /* Queue 120 ms of silence to flush the BSP's 6 x 240 DMA frames before mute. */
    memset(s_voice.frame, 0, sizeof(s_voice.frame));
    /* A single key edge must bypass the drain even if the key is released. */
    for (unsigned i = 0; !interrupted && result == ESP_OK && i < DRAIN_FRAMES; ++i) {
        if (cancelled && cancelled()) {
            break;
        }
        if (esp_codec_dev_write(s_voice.speaker, s_voice.frame, (int)sizeof(s_voice.frame)) != ESP_CODEC_DEV_OK) {
            result = ESP_FAIL;
        }
    }
    if (opened && esp_codec_dev_set_out_mute(s_voice.speaker, true) != ESP_CODEC_DEV_OK) {
        result = ESP_FAIL;
    }
    result = close_codec(s_voice.speaker, result);
    release();
    return result;
}
