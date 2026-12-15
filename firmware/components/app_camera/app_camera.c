// SPDX-License-Identifier: Apache-2.0
#include "app_camera.h"

#include <stdlib.h>
#include <string.h>
#include "driver/jpeg_encode.h"
#include "mbedtls/platform_util.h"
#include "mosaico_module_camera.h"

enum {
    JPEG_LIMIT = 256 * 1024,
    JPEG_MAX_PADDING = 128,
    JPEG_QUALITY = 76,
    JPEG_TIMEOUT_MS = 750,
    DISCOVERY_MS = 1000,
    FRAME_TIMEOUT_MS = 1000,
    PREVIEW_ATTEMPTS = 6,
};

// Sole owner: the voice worker. The BSP retains its handle on a failed delete.
// Keep any unreleased loan reachable for cleanup before the next capture.
static struct {
    mosaico_camera_handle_t camera;
    mosaico_camera_frame_t frame;
    app_camera_stage_t stage;
    bool streaming;
    bool borrowed;
    bool restarted;
} capture;

app_camera_stage_t app_camera_last_stage(void)
{
    return capture.stage;
}

static esp_err_t return_frame(void)
{
    if (!capture.borrowed) return ESP_OK;
    esp_err_t err = mosaico_camera_return_frame(capture.camera, &capture.frame);
    if (err == ESP_OK) {
        capture.borrowed = false;
        capture.frame = (mosaico_camera_frame_t){0};
    } else {
        capture.stage = APP_CAMERA_RETURN;
    }
    return err;
}

static esp_err_t close_camera(void)
{
    capture.streaming = false;
    if (!capture.camera) return ESP_OK;
    esp_err_t err = return_frame();
    if (err != ESP_OK) return err;
    // The BSP stops the stream, unmaps buffers, closes video and releases the slot.
    err = mosaico_camera_del(capture.camera);
    if (err == ESP_OK) capture.camera = NULL;
    else capture.stage = APP_CAMERA_CLOSE;
    return err;
}

esp_err_t app_camera_preview_close(void)
{
    esp_err_t err = close_camera();
    if (err != ESP_OK) {
        // Retry cleanup only. The caller must discard the image even on recovery.
        const esp_err_t retry = close_camera();
        if (retry != ESP_OK) return retry;
    }
    return err;
}

static esp_err_t fail_capture(esp_err_t error)
{
    const esp_err_t cleanup = app_camera_preview_close();
    return cleanup == ESP_OK ? error : cleanup;
}

static esp_err_t borrow_frame(bool (*cancel)(void), bool preview)
{
    const int attempts = preview ? PREVIEW_ATTEMPTS : 1;
    for (int i = 0; i < attempts; ++i) {
        if (i && cancel()) return ESP_ERR_INVALID_STATE;
        esp_err_t err = mosaico_camera_get_frame(capture.camera, &capture.frame);
        if (err == ESP_ERR_TIMEOUT && !capture.restarted && i + 1 < attempts) {
            // A second dequeue cannot rearm stalled DVP DMA. No outstanding
            // loan exists here. The BSP stops, requeues and starts the stream.
            if (cancel()) return ESP_ERR_INVALID_STATE;
            err = mosaico_camera_restart(capture.camera);
            if (err != ESP_OK) {
                capture.stage = APP_CAMERA_RESTART;
                return err;
            }
            capture.restarted = true;
            continue;
        }
        // A flagged/empty buffer was already requeued by the BSP. No loan.
        if (err == ESP_ERR_INVALID_SIZE) continue;
        if (err != ESP_OK) return err;
        capture.borrowed = true;
        if (cancel()) return ESP_ERR_INVALID_STATE;
        const mosaico_camera_frame_t *frame = &capture.frame;
        if (!frame->data || frame->pixel_format != V4L2_PIX_FMT_UYVY ||
            !((frame->width == 1024 && frame->height == 768) ||
              (frame->width == 1280 && frame->height == 720)) ||
            (frame->bytes_per_line && frame->bytes_per_line != frame->width * 2) ||
            frame->size > frame->width * frame->height * 2) {
            capture.stage = APP_CAMERA_FORMAT;
            return ESP_ERR_INVALID_SIZE;
        }
        if (frame->size == frame->width * frame->height * 2) return ESP_OK;
        // A short but successfully dequeued frame belongs to us. Release it
        // before retrying. Never display or encode a partial frame.
        err = return_frame();
        if (err != ESP_OK) return err;
    }
    return ESP_ERR_INVALID_SIZE;
}

static esp_err_t encode_frame(app_camera_photo_t *result, bool (*cancel)(void))
{
    const mosaico_camera_frame_t *frame = &capture.frame;
    const jpeg_encode_memory_alloc_cfg_t memory = {.buffer_direction = JPEG_ENC_ALLOC_OUTPUT_BUFFER};
    size_t capacity = 0;
    uint8_t *data = jpeg_alloc_encoder_mem(JPEG_LIMIT, &memory, &capacity);
    if (!data || capacity < JPEG_LIMIT) {
        free(data);
        return ESP_ERR_NO_MEM;
    }
    result->data = data;
    const jpeg_encode_engine_cfg_t engine_config = {.timeout_ms = JPEG_TIMEOUT_MS};
    jpeg_encoder_handle_t engine = NULL;
    esp_err_t err = jpeg_new_encoder_engine(&engine_config, &engine);
    if (err != ESP_OK) return err;

    const jpeg_encode_cfg_t config = {
        .width = frame->width,
        .height = frame->height,
        .src_type = JPEG_ENCODE_IN_FORMAT_YUV422,
        .sub_sample = JPEG_DOWN_SAMPLING_YUV422,
        .image_quality = JPEG_QUALITY,
    };
    uint32_t size = 0;
    err = cancel() ? ESP_ERR_INVALID_STATE :
          jpeg_encoder_process(engine, &config, frame->data, (uint32_t)frame->size,
                               data, JPEG_LIMIT, &size);
    const esp_err_t cleanup = jpeg_del_encoder_engine(engine);
    if (err != ESP_OK) return err;
    if (cleanup != ESP_OK) return cleanup;
    if (size > JPEG_LIMIT) return ESP_ERR_INVALID_RESPONSE;
    // Some DMA payloads include alignment bytes. Never transmit past the EOI.
    uint32_t padding = 0;
    while (size > 4 && padding < JPEG_MAX_PADDING &&
           (data[size - 1] == 0 || data[size - 1] == 0xff)) {
        --size;
        ++padding;
    }
    if (size <= 4 || data[0] != 0xff || data[1] != 0xd8 ||
        data[size - 2] != 0xff || data[size - 1] != 0xd9) {
        return ESP_ERR_INVALID_RESPONSE;
    }
    result->size = size;
    return ESP_OK;
}

static esp_err_t start_camera(bool (*cancel)(void))
{
    if (cancel()) return ESP_ERR_INVALID_STATE;
    mosaico_camera_config_t config = MOSAICO_CAMERA_DEFAULT_CONFIG();
    config.slot = MOSAICO_MODULE_MGR_SLOT_LEFT;
    config.discovery_timeout_ms = DISCOVERY_MS;
    config.frame_timeout_ms = FRAME_TIMEOUT_MS;
    capture.stage = APP_CAMERA_DISCOVERY;
    esp_err_t err = mosaico_camera_new(&config, &capture.camera);
    if (err == ESP_ERR_TIMEOUT) return ESP_ERR_NOT_FOUND;
    if (err != ESP_OK) return err;
    if (cancel()) return ESP_ERR_INVALID_STATE;
    capture.stage = APP_CAMERA_OPEN;
    err = mosaico_camera_open(capture.camera);
    if (err != ESP_OK) return err;
    if (cancel()) return ESP_ERR_INVALID_STATE;
    // On a warm-up failure let fail_capture release the whole device. Only
    // the foreground worker may start a fresh session after the settling delay.
    capture.stage = APP_CAMERA_STREAM;
    err = mosaico_camera_start_stream(capture.camera);
    if (err != ESP_OK) return err;
    if (cancel()) return ESP_ERR_INVALID_STATE;
    capture.streaming = true;
    return ESP_OK;
}

esp_err_t app_camera_preview_open(bool (*cancel)(void))
{
    if (!cancel) return fail_capture(ESP_ERR_INVALID_ARG);
    if (capture.streaming) return fail_capture(ESP_ERR_INVALID_STATE);
    esp_err_t err = close_camera();
    if (err != ESP_OK) return err;
    err = start_camera(cancel);
    return err == ESP_OK ? ESP_OK : fail_capture(err);
}

static inline uint16_t channel(int value)
{
    if (value <= 0) return 0;
    return value >= 255 * 256 ? 255 : (uint16_t)(value >> 8);
}

// BT.601 limited-range UYVY. Average a small 2x2 area in each sample to
// reduce flicker on fine print. The sensor frame remains untouched for JPEG.
static inline uint16_t preview_pixel(const uint8_t *above, const uint8_t *below)
{
    int y = (above[1] + above[3] + below[1] + below[3] + 2) / 4 - 16;
    int u = (above[0] + below[0] + 1) / 2 - 128;
    int v = (above[2] + below[2] + 1) / 2 - 128;
    int luma = 298 * y + 128;
    uint16_t red = channel(luma + 409 * v);
    uint16_t green = channel(luma - 100 * u - 208 * v);
    uint16_t blue = channel(luma + 516 * u);
    return (uint16_t)(((red & 0xf8u) << 8) | ((green & 0xfcu) << 3) | (blue >> 3));
}

static esp_err_t render_preview(uint16_t *pixels, bool (*cancel)(void))
{
    const mosaico_camera_frame_t *frame = &capture.frame;
    const uint8_t *raw = frame->data;
    const uint32_t stride = frame->width * 2;
    // Match the BSP model orientation: 90 degrees counter-clockwise, no mirror.
    // The two validated formats fit the height exactly, at 240 or 180 px wide.
    const uint32_t height = APP_CAMERA_PREVIEW_HEIGHT;
    const uint32_t width = frame->height * height / frame->width;
    const uint32_t left = (APP_CAMERA_PREVIEW_WIDTH - width) / 2;
    if (left) memset(pixels, 0, APP_CAMERA_PREVIEW_PIXELS * sizeof(*pixels));

    // Walk a short band of destination rows at a time for locality in PSRAM.
    enum { BAND = 16 };
    _Static_assert(APP_CAMERA_PREVIEW_HEIGHT % BAND == 0, "Preview needs whole row bands");
    for (uint32_t top = 0; top < height; top += BAND) {
        if (cancel()) return ESP_ERR_INVALID_STATE;
        uint16_t offset[BAND];
        for (uint32_t i = 0; i < BAND; ++i) {
            uint32_t x = frame->width - 1 - ((top + i) * 2 + 1) * frame->width / (height * 2);
            offset[i] = (uint16_t)((x & ~1u) * 2);
        }
        for (uint32_t col = 0; col < width; ++col) {
            uint32_t row = (col * 2 + 1) * frame->height / (width * 2);
            const uint8_t *below = raw + row * stride;
            // Both sensors downsample by at least 3.2x, so row is always >= 1.
            const uint8_t *above = below - stride;
            uint16_t *dest = pixels + top * APP_CAMERA_PREVIEW_WIDTH + left + col;
            for (uint32_t i = 0; i < BAND; ++i) {
                dest[i * APP_CAMERA_PREVIEW_WIDTH] = preview_pixel(above + offset[i], below + offset[i]);
            }
        }
    }
    return cancel() ? ESP_ERR_INVALID_STATE : ESP_OK;
}

bool app_camera_preview_restarted(void)
{
    return capture.restarted && capture.streaming && capture.borrowed;
}

esp_err_t app_camera_preview_next(uint16_t *rgb565, size_t pixels, bool (*cancel)(void))
{
    capture.restarted = false;
    if (!rgb565 || pixels < APP_CAMERA_PREVIEW_PIXELS) return fail_capture(ESP_ERR_INVALID_ARG);
    esp_err_t err = ESP_OK;
    if (!cancel) {
        err = ESP_ERR_INVALID_ARG;
    } else if (!capture.streaming || cancel()) {
        err = ESP_ERR_INVALID_STATE;
    } else {
        // A successful preview pins one frame until the next request or shutter.
        capture.stage = capture.borrowed ? APP_CAMERA_NEXT_FRAME : APP_CAMERA_FIRST_FRAME;
        err = return_frame();
        if (err == ESP_OK) err = borrow_frame(cancel, true);
        if (err == ESP_OK) err = render_preview(rgb565, cancel);
    }
    if (err != ESP_OK) {
        memset(rgb565, 0, APP_CAMERA_PREVIEW_PIXELS * sizeof(*rgb565));
        return fail_capture(err);
    }
    return ESP_OK;
}

static esp_err_t finish_photo(app_camera_photo_t *photo, bool (*cancel)(void))
{
    app_camera_photo_t staged = {0};
    capture.stage = APP_CAMERA_ENCODE;
    esp_err_t err = encode_frame(&staged, cancel);
    const esp_err_t cleanup = app_camera_preview_close();
    if (cleanup != ESP_OK) err = cleanup;
    if (err == ESP_OK && cancel()) err = ESP_ERR_INVALID_STATE;
    if (err != ESP_OK) {
        app_camera_release(&staged);
        return err;
    }
    *photo = staged;
    return ESP_OK;
}

esp_err_t app_camera_preview_shutter(app_camera_photo_t *photo, bool (*cancel)(void))
{
    if (photo) *photo = (app_camera_photo_t){0};
    if (!photo || !cancel) return fail_capture(ESP_ERR_INVALID_ARG);
    if (!capture.streaming || !capture.borrowed || cancel()) return fail_capture(ESP_ERR_INVALID_STATE);
    return finish_photo(photo, cancel);
}

esp_err_t app_camera_capture(app_camera_photo_t *photo, bool (*cancel)(void))
{
    if (!photo) return ESP_ERR_INVALID_ARG;
    *photo = (app_camera_photo_t){0};
    esp_err_t err = app_camera_preview_open(cancel);
    if (err != ESP_OK) return err;
    capture.stage = APP_CAMERA_FIRST_FRAME;
    err = borrow_frame(cancel, false);
    if (err != ESP_OK) return fail_capture(err);
    return finish_photo(photo, cancel);
}

void app_camera_release(app_camera_photo_t *photo)
{
    if (!photo) return;
    if (photo->data) {
        mbedtls_platform_zeroize(photo->data, JPEG_LIMIT);
        free(photo->data);
    }
    *photo = (app_camera_photo_t){0};
}
