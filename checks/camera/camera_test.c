// SPDX-License-Identifier: Apache-2.0
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "app_camera.h"
#include "driver/jpeg_encode.h"
#include "mbedtls/platform_util.h"
#include "mosaico_module_camera.h"

enum { LIMIT = 256 * 1024, PREVIEW_ATTEMPTS = 6 };
static struct mosaico_camera_t { int marker; } cameras[2];
static struct mock_encoder { int marker; } encoder;
static uint8_t raw[1280 * 720 * 2];
static uint16_t preview[APP_CAMERA_PREVIEW_PIXELS];

typedef enum {
    NORMAL, WIDE, UNPLUGGED, NEW_FAILED, OPEN_FAILED, START_FAILED, FRAME_TIMEOUT,
    WRONG_FORMAT, WRONG_SIZE, WRONG_STRIDE, ALLOC_FAILED, ENGINE_FAILED, ENCODE_TIMEOUT,
    OVERSIZE, TRUNCATED, PADDED, ENGINE_CLOSE_FAILED, RETURN_FAILED, DELETE_FAILED, RETURN_BLOCKED,
    DRIVER_DROPPED, START_TIMEOUT_ONCE, START_TIMEOUT_DELETE_FAILED, RESTART_FAILED
} scenario_t;

static struct test_state {
    scenario_t scenario;
    scenario_t frames[PREVIEW_ATTEMPTS];
    mosaico_camera_handle_t handle;
    bool active, started, borrowed, encoding, chart;
    bool stalled, cancel_after_restart;
    int cancel_at, polls, claims, loans, encoded, returns, deletes;
    int starts, stops, restarts, gets, cancel_after_get;
    uint8_t *allocated;
} run;

static bool cancel(void)
{
    return ++run.polls == run.cancel_at || (run.cancel_after_get && run.gets >= run.cancel_after_get) ||
           (run.cancel_after_restart && run.restarts);
}

// Four quadrants in sensor coordinates. On the second frame red becomes white.
static void draw_chart(uint32_t width, uint32_t height)
{
    static const uint8_t colors[][4] = {
        {90, 81, 240, 81}, {54, 145, 34, 145}, {240, 41, 110, 41}, {128, 235, 128, 235},
    };
    for (uint32_t y = 0; y < height; ++y) {
        for (uint32_t x = 0; x < width; x += 2) {
            unsigned index = (x >= width / 2 ? 1u : 0u) + (y >= height / 2 ? 2u : 0u);
            if (index == 0 && run.loans) index = 3;
            memcpy(raw + (y * width + x) * 2, colors[index], 4);
        }
    }
}

esp_err_t mosaico_camera_new(const mosaico_camera_config_t *cfg, mosaico_camera_handle_t *out)
{
    assert(!run.active && !run.borrowed && !run.encoding && !*out);
    assert(cfg->slot == MOSAICO_MODULE_MGR_SLOT_LEFT && !cfg->allow_unidentified);
    assert(cfg->pixel_format == V4L2_PIX_FMT_UYVY && cfg->buffer_count == 2);
    assert(!cfg->width && !cfg->height && cfg->discovery_timeout_ms && cfg->frame_timeout_ms);
    assert(cfg->discovery_timeout_ms <= 1500 && cfg->frame_timeout_ms <= 1000);
    ++run.claims;
    if (run.scenario == UNPLUGGED) return ESP_ERR_TIMEOUT;
    run.active = true;
    // Alternate handles so a second claim cannot silently reuse a stale reference.
    run.handle = &cameras[run.claims % 2];
    *out = run.handle;
    return run.scenario == NEW_FAILED ? ESP_FAIL : ESP_OK;
}

esp_err_t mosaico_camera_open(mosaico_camera_handle_t handle)
{
    assert(handle == run.handle && run.active && !run.started);
    return run.scenario == OPEN_FAILED ? ESP_FAIL : ESP_OK;
}

esp_err_t mosaico_camera_start_stream(mosaico_camera_handle_t handle)
{
    assert(handle == run.handle && run.active && !run.started);
    ++run.starts;
    if ((run.scenario == START_TIMEOUT_ONCE || run.scenario == START_TIMEOUT_DELETE_FAILED) &&
        run.starts == 1) return ESP_ERR_TIMEOUT;
    if (run.scenario == START_FAILED) return ESP_FAIL;
    run.started = true;
    return ESP_OK;
}

esp_err_t mosaico_camera_stop_stream(mosaico_camera_handle_t handle)
{
    assert(handle == run.handle && run.active && !run.borrowed);
    ++run.stops;
    return ESP_OK;
}

esp_err_t mosaico_camera_restart(mosaico_camera_handle_t handle)
{
    assert(handle == run.handle && run.active && run.started && run.stalled);
    assert(!run.borrowed && !run.encoding);
    ++run.restarts;
    if (run.scenario == RESTART_FAILED) return ESP_FAIL;
    run.stalled = false;
    return ESP_OK;
}

esp_err_t mosaico_camera_get_frame(mosaico_camera_handle_t handle, mosaico_camera_frame_t *frame)
{
    assert(handle == run.handle && run.started && !run.borrowed && !run.stalled);
    scenario_t fault = run.scenario;
    if (run.gets < PREVIEW_ATTEMPTS && run.frames[run.gets] != NORMAL) fault = run.frames[run.gets];
    ++run.gets;
    if (fault == FRAME_TIMEOUT) {
        run.stalled = true;
        return ESP_ERR_TIMEOUT;
    }
    if (fault == DRIVER_DROPPED) return ESP_ERR_INVALID_SIZE; // Already requeued by the BSP.
    uint32_t width = run.scenario == WIDE ? 1280 : 1024;
    uint32_t height = run.scenario == WIDE ? 720 : 768;
    if (run.chart) draw_chart(width, height);
    *frame = (mosaico_camera_frame_t){
        .data = raw, .width = width, .height = height,
        .bytes_per_line = fault == WRONG_STRIDE ? width : width * 2,
        .size = fault == WRONG_SIZE ? 1 : width * height * 2,
        .pixel_format = fault == WRONG_FORMAT ? 0 : V4L2_PIX_FMT_UYVY,
    };
    ++run.loans;
    run.borrowed = true;
    return ESP_OK;
}

esp_err_t mosaico_camera_return_frame(mosaico_camera_handle_t handle, const mosaico_camera_frame_t *frame)
{
    assert(handle == run.handle && run.borrowed && !run.encoding && frame->data == raw);
    ++run.returns;
    if (run.scenario == RETURN_BLOCKED || (run.scenario == RETURN_FAILED && run.returns == 1)) return ESP_FAIL;
    run.borrowed = false;
    return ESP_OK;
}

esp_err_t mosaico_camera_del(mosaico_camera_handle_t handle)
{
    assert(handle == run.handle && run.active && !run.borrowed && !run.encoding);
    ++run.deletes;
    if ((run.scenario == DELETE_FAILED || run.scenario == START_TIMEOUT_DELETE_FAILED) &&
        run.deletes == 1) return ESP_FAIL;
    run.active = run.started = run.stalled = false;
    return ESP_OK;
}

void *jpeg_alloc_encoder_mem(size_t size, const jpeg_encode_memory_alloc_cfg_t *cfg, size_t *capacity)
{
    assert(size == LIMIT && cfg->buffer_direction == JPEG_ENC_ALLOC_OUTPUT_BUFFER);
    assert(run.borrowed && !run.allocated);
    if (run.scenario == ALLOC_FAILED) return NULL;
    *capacity = size;
    run.allocated = malloc(size);
    assert(run.allocated);
    memset(run.allocated, 0xaa, size);
    return run.allocated;
}

esp_err_t jpeg_new_encoder_engine(const jpeg_encode_engine_cfg_t *cfg, jpeg_encoder_handle_t *out)
{
    assert(cfg->timeout_ms > 0 && cfg->timeout_ms <= 1000 && !run.encoding);
    if (run.scenario == ENGINE_FAILED) return ESP_ERR_NO_MEM;
    *out = &encoder;
    run.encoding = true;
    return ESP_OK;
}

esp_err_t jpeg_encoder_process(jpeg_encoder_handle_t engine, const jpeg_encode_cfg_t *cfg,
                               const uint8_t *source, uint32_t length, uint8_t *out,
                               uint32_t capacity, uint32_t *size)
{
    assert(engine == &encoder && run.encoding && run.borrowed && source == raw);
    assert(cfg->width == (run.scenario == WIDE ? 1280u : 1024u));
    assert(cfg->height == (run.scenario == WIDE ? 720u : 768u));
    assert(length == cfg->width * cfg->height * 2 && capacity == LIMIT && out == run.allocated);
    assert(cfg->src_type == JPEG_ENCODE_IN_FORMAT_YUV422 && cfg->sub_sample == JPEG_DOWN_SAMPLING_YUV422);
    ++run.encoded;
    if (run.scenario == ENCODE_TIMEOUT) return ESP_ERR_TIMEOUT;
    *size = run.scenario == WIDE ? LIMIT : 128;
    out[0] = 0xff;
    out[1] = 0xd8;
    out[2] = source[1]; // Test-only marker from the exact source frame.
    out[*size - 2] = 0xff;
    out[*size - 1] = run.scenario == TRUNCATED ? 0 : 0xd9;
    if (run.scenario == PADDED) {
        out[(*size)++] = 0;
        out[(*size)++] = 0xff;
    }
    if (run.scenario == OVERSIZE) *size = LIMIT + 1;
    return ESP_OK;
}

esp_err_t jpeg_del_encoder_engine(jpeg_encoder_handle_t engine)
{
    assert(engine == &encoder && run.encoding);
    run.encoding = false;
    return run.scenario == ENGINE_CLOSE_FAILED ? ESP_FAIL : ESP_OK;
}

void mbedtls_platform_zeroize(void *ptr, size_t size)
{
    assert(ptr == run.allocated && size == LIMIT);
    memset(ptr, 0, size);
    run.allocated = NULL;
}

static void check(scenario_t scenario, int cancel_at, esp_err_t expected)
{
    run = (struct test_state){.scenario = scenario, .cancel_at = cancel_at};
    app_camera_photo_t photo = {0};
    assert(app_camera_capture(&photo, cancel) == expected);
    assert(!run.active && !run.borrowed && !run.encoding);
    assert(!run.restarts && !run.stops);
    if (scenario == FRAME_TIMEOUT) assert(run.gets == 1);
    assert(run.claims == (cancel_at != 1) && run.loans <= 1 && run.encoded <= 1);
    if (expected == ESP_OK) {
        assert(photo.data == run.allocated && photo.size == (scenario == WIDE ? LIMIT : 128));
        assert(run.encoded == 1 && run.returns == 1 && run.deletes == 1);
        app_camera_release(&photo);
    }
    assert(!photo.data && !photo.size && !run.allocated);
    if (cancel_at) assert(run.polls == cancel_at);
    if (scenario == RETURN_FAILED) assert(run.returns == 2);
    if (scenario == DELETE_FAILED) assert(run.deletes == 2);
    app_camera_release(&photo);
}

static void check_retained_loan(void)
{
    run = (struct test_state){.scenario = RETURN_BLOCKED};
    app_camera_photo_t photo = {0};
    assert(app_camera_capture(&photo, cancel) == ESP_FAIL);
    assert(run.borrowed && run.returns == 2 && !photo.data && !run.allocated);
    assert(app_camera_capture(&photo, cancel) == ESP_FAIL);
    assert(run.claims == 1 && run.returns == 3 && !run.deletes && !photo.data);
    run.scenario = NORMAL;
    assert(app_camera_capture(&photo, cancel) == ESP_OK);
    assert(run.claims == 2 && run.deletes == 2 && !run.borrowed && photo.data);
    app_camera_release(&photo);
}

static void check_preview(scenario_t sensor)
{
    run = (struct test_state){.scenario = sensor, .chart = true};
    assert(app_camera_preview_open(cancel) == ESP_OK);
    assert(run.active && run.started && !run.loans && !run.allocated);
    memset(preview, 0xff, sizeof(preview));
    const int border = sensor == WIDE ? 30 : 0;
    for (int n = 1; n <= 2; ++n) {
        assert(app_camera_preview_next(preview, APP_CAMERA_PREVIEW_PIXELS, cancel) == ESP_OK);
        assert(run.loans == n && run.returns == n - 1 && run.borrowed);
        assert(!run.encoded && !run.allocated);
        for (int y = 0; y < 320; ++y) {
            for (int x = 0; x < 240; ++x) {
                uint16_t expected;
                if (x < border || x >= 240 - border) expected = 0;
                else if (y < 160) expected = x < 120 ? 0x07e0 : 0xffff;
                else expected = x < 120 ? (n == 1 ? 0xf800 : 0xffff) : 0x001f;
                assert(preview[y * 240 + x] == expected);
            }
        }
    }
    app_camera_photo_t photo = {0};
    assert(app_camera_preview_shutter(&photo, cancel) == ESP_OK);
    assert(run.claims == 1 && run.loans == 2 && run.returns == 2 && run.encoded == 1);
    assert(!run.active && !run.borrowed && !run.encoding && run.deletes == 1);
    assert(photo.data && photo.data[2] == 235 && preview[319 * 240 + border] == 0xffff);
    assert(app_camera_preview_close() == ESP_OK && run.deletes == 1);
    app_camera_release(&photo);
    assert(!run.allocated && !photo.data);
    assert(app_camera_preview_shutter(&photo, cancel) == ESP_ERR_INVALID_STATE);
    assert(!photo.data && run.encoded == 1);
}

static void check_startup_timeout(void)
{
    run = (struct test_state){.scenario = START_TIMEOUT_ONCE};
    assert(app_camera_preview_open(cancel) == ESP_ERR_TIMEOUT);
    assert(app_camera_last_stage() == APP_CAMERA_STREAM);
    assert(run.claims == 1 && run.starts == 1 && run.deletes == 1 && !run.active);
    assert(!run.stops && !run.restarts && !run.gets);
    // Only the worker may retry after a clean release. Its next open must
    // claim a fresh handle, including sensor and slot initialization.
    mosaico_camera_handle_t first = run.handle;
    assert(app_camera_preview_open(cancel) == ESP_OK);
    assert(run.claims == 2 && run.starts == 2 && run.started && run.handle != first);
    assert(app_camera_preview_next(preview, APP_CAMERA_PREVIEW_PIXELS, cancel) == ESP_OK);
    assert(app_camera_preview_close() == ESP_OK);
    assert(run.gets == 1 && run.returns == 1 && run.deletes == 2 && !run.active);

    // A recovered teardown failure must still suppress a worker retry.
    run = (struct test_state){.scenario = START_TIMEOUT_DELETE_FAILED};
    assert(app_camera_preview_open(cancel) == ESP_FAIL);
    assert(app_camera_last_stage() == APP_CAMERA_CLOSE);
    assert(run.claims == 1 && run.starts == 1 && run.deletes == 2 && !run.active);
    assert(!run.stops && !run.restarts && !run.gets);
}

static void check_preview_recovery(void)
{
    // Driver errors have no loan. Both short loans must be returned before
    // the next attempt. Only the final complete frame may reach the encoder.
    run = (struct test_state){
        .chart = true,
        .frames = {DRIVER_DROPPED, WRONG_SIZE, FRAME_TIMEOUT, WRONG_SIZE, DRIVER_DROPPED, NORMAL},
    };
    assert(app_camera_preview_open(cancel) == ESP_OK);
    assert(app_camera_preview_next(preview, APP_CAMERA_PREVIEW_PIXELS, cancel) == ESP_OK);
    assert(run.gets == PREVIEW_ATTEMPTS && run.loans == 3 && run.returns == 2 && run.borrowed);
    assert(run.restarts == 1 && run.claims == 1);
    assert(preview[319 * 240] == 0xffff);
    app_camera_photo_t photo = {0};
    assert(app_camera_preview_shutter(&photo, cancel) == ESP_OK);
    assert(run.gets == PREVIEW_ATTEMPTS && run.returns == 3 && run.encoded == 1);
    assert(photo.data && photo.data[2] == 235 && !run.borrowed && !run.active);
    app_camera_release(&photo);
}

static void check_live_restart(void)
{
    run = (struct test_state){
        .chart = true,
        .frames = {NORMAL, FRAME_TIMEOUT, NORMAL, FRAME_TIMEOUT, NORMAL},
    };
    assert(app_camera_preview_open(cancel) == ESP_OK);
    assert(app_camera_preview_next(preview, APP_CAMERA_PREVIEW_PIXELS, cancel) == ESP_OK);
    assert(run.borrowed && !run.restarts && preview[319 * 240] == 0xf800);
    assert(!app_camera_preview_restarted());
    // Each new preview call gets its own restart allowance. The old loan
    // must already be back in the driver before restarting a stalled stream.
    for (int n = 1; n <= 2; ++n) {
        assert(app_camera_preview_next(preview, APP_CAMERA_PREVIEW_PIXELS, cancel) == ESP_OK);
        assert(run.restarts == n && run.gets == 2 * n + 1 && run.claims == 1);
        assert(app_camera_preview_restarted());
        assert(run.loans == n + 1 && run.returns == n && run.borrowed);
        assert(preview[319 * 240] == 0xffff);
    }
    app_camera_photo_t photo = {0};
    assert(app_camera_preview_shutter(&photo, cancel) == ESP_OK);
    assert(run.gets == 5 && run.returns == 3 && run.encoded == 1 && run.deletes == 1);
    assert(!app_camera_preview_restarted());
    assert(photo.data && photo.data[2] == 235 && !run.borrowed && !run.active);
    app_camera_release(&photo);
}

static void check_retry_limit(struct test_state setup, esp_err_t expected, int gets, int loans, int returns)
{
    run = setup;
    assert(app_camera_preview_open(cancel) == ESP_OK);
    memset(preview, 0xff, sizeof(preview));
    assert(app_camera_preview_next(preview, APP_CAMERA_PREVIEW_PIXELS, cancel) == expected);
    assert(run.gets == gets && run.loans == loans && run.returns == returns);
    assert(!run.active && !run.borrowed && !run.encoded && !run.allocated);
    assert(run.deletes == 1 && app_camera_preview_close() == ESP_OK);
    for (size_t i = 0; i < APP_CAMERA_PREVIEW_PIXELS; ++i) assert(preview[i] == 0);
}

static void check_preview_failures(void)
{
    check_retry_limit((struct test_state){.scenario = DRIVER_DROPPED},
                      ESP_ERR_INVALID_SIZE, PREVIEW_ATTEMPTS, 0, 0);
    assert(app_camera_last_stage() == APP_CAMERA_FIRST_FRAME);
    check_retry_limit((struct test_state){.scenario = WRONG_SIZE},
                      ESP_ERR_INVALID_SIZE, PREVIEW_ATTEMPTS, PREVIEW_ATTEMPTS, PREVIEW_ATTEMPTS);
    check_retry_limit((struct test_state){.scenario = FRAME_TIMEOUT}, ESP_ERR_TIMEOUT, 2, 0, 0);
    assert(run.restarts == 1 && app_camera_last_stage() == APP_CAMERA_FIRST_FRAME);
    // No restart if the six-attempt budget is already exhausted.
    check_retry_limit((struct test_state){.scenario = DRIVER_DROPPED,
                                          .frames = {[PREVIEW_ATTEMPTS - 1] = FRAME_TIMEOUT}},
                      ESP_ERR_TIMEOUT, PREVIEW_ATTEMPTS, 0, 0);
    assert(!run.restarts);
    check_retry_limit((struct test_state){.scenario = RESTART_FAILED, .frames = {FRAME_TIMEOUT}},
                      ESP_FAIL, 1, 0, 0);
    assert(run.restarts == 1 && app_camera_last_stage() == APP_CAMERA_RESTART);
    check_retry_limit((struct test_state){.scenario = FRAME_TIMEOUT, .cancel_after_get = 1},
                      ESP_ERR_INVALID_STATE, 1, 0, 0);
    assert(!run.restarts);
    check_retry_limit((struct test_state){.scenario = FRAME_TIMEOUT, .cancel_after_restart = true},
                      ESP_ERR_INVALID_STATE, 1, 0, 0);
    assert(run.restarts == 1);
    check_retry_limit((struct test_state){.scenario = WRONG_FORMAT}, ESP_ERR_INVALID_SIZE, 1, 1, 1);
    assert(app_camera_last_stage() == APP_CAMERA_FORMAT);
    check_retry_limit((struct test_state){.scenario = WRONG_STRIDE}, ESP_ERR_INVALID_SIZE, 1, 1, 1);
    check_retry_limit((struct test_state){.scenario = DRIVER_DROPPED, .cancel_after_get = 1},
                      ESP_ERR_INVALID_STATE, 1, 0, 0);
    check_retry_limit((struct test_state){.scenario = WRONG_SIZE, .cancel_after_get = 2},
                      ESP_ERR_INVALID_STATE, 2, 2, 2);
    // A failed QBUF can be retried during teardown only, never followed by DQBUF.
    check_retry_limit((struct test_state){.scenario = RETURN_FAILED, .frames = {WRONG_SIZE}},
                      ESP_FAIL, 1, 1, 2);
    assert(app_camera_last_stage() == APP_CAMERA_RETURN);
}

static void check_dropped_preview(scenario_t scenario, int cancel_after, esp_err_t expected)
{
    run = (struct test_state){0};
    assert(app_camera_preview_open(cancel) == ESP_OK);
    assert(app_camera_preview_next(preview, APP_CAMERA_PREVIEW_PIXELS, cancel) == ESP_OK);
    run.scenario = scenario;
    if (cancel_after) run.cancel_at = run.polls + cancel_after;
    assert(app_camera_preview_next(preview, APP_CAMERA_PREVIEW_PIXELS, cancel) == expected);
    for (size_t i = 0; i < APP_CAMERA_PREVIEW_PIXELS; ++i) assert(preview[i] == 0);
    assert(!run.active && !run.borrowed && !run.allocated && !run.encoded);
    assert(app_camera_preview_close() == ESP_OK && run.deletes == 1);
}

static void check_failed_shutter(scenario_t scenario, int cancel_after, esp_err_t expected)
{
    run = (struct test_state){0};
    assert(app_camera_preview_open(cancel) == ESP_OK);
    assert(app_camera_preview_next(preview, APP_CAMERA_PREVIEW_PIXELS, cancel) == ESP_OK);
    run.scenario = scenario;
    if (cancel_after) run.cancel_at = run.polls + cancel_after;
    app_camera_photo_t photo = {0};
    assert(app_camera_preview_shutter(&photo, cancel) == expected);
    assert(!photo.data && !photo.size && !run.active && !run.borrowed && !run.encoding && !run.allocated);
    assert(run.claims == 1 && run.loans == 1);
    assert(app_camera_preview_close() == ESP_OK);
}

static void check_preview_lifecycle(void)
{
    run = (struct test_state){0};
    assert(app_camera_preview_open(NULL) == ESP_ERR_INVALID_ARG);
    assert(app_camera_preview_next(preview, APP_CAMERA_PREVIEW_PIXELS, cancel) == ESP_ERR_INVALID_STATE);
    assert(app_camera_preview_open(cancel) == ESP_OK);
    app_camera_photo_t photo = {0};
    assert(app_camera_preview_shutter(&photo, cancel) == ESP_ERR_INVALID_STATE);
    assert(!photo.data && !run.loans && !run.active);
    assert(app_camera_preview_open(cancel) == ESP_OK);
    assert(app_camera_preview_next(preview, APP_CAMERA_PREVIEW_PIXELS - 1, cancel) == ESP_ERR_INVALID_ARG);
    assert(!run.active && !run.loans);
    assert(app_camera_preview_open(cancel) == ESP_OK);
    assert(app_camera_preview_next(preview, APP_CAMERA_PREVIEW_PIXELS, cancel) == ESP_OK);
    assert(app_camera_preview_close() == ESP_OK);
    assert(app_camera_preview_close() == ESP_OK);
    assert(!run.active && run.claims == 3 && run.deletes == 3);
    assert(run.loans == 1 && run.returns == 1 && !run.encoded && !run.allocated);
}

int main(void)
{
    app_camera_photo_t photo = {0};
    assert(app_camera_capture(NULL, cancel) == ESP_ERR_INVALID_ARG);
    assert(app_camera_capture(&photo, NULL) == ESP_ERR_INVALID_ARG && !run.claims);
    app_camera_release(NULL);
    check(NORMAL, 0, ESP_OK);
    check(WIDE, 0, ESP_OK);
    check(PADDED, 0, ESP_OK);
    for (int i = 1; i <= 7; ++i) check(NORMAL, i, ESP_ERR_INVALID_STATE);
    check(UNPLUGGED, 0, ESP_ERR_NOT_FOUND);
    check(NEW_FAILED, 0, ESP_FAIL);
    check(OPEN_FAILED, 0, ESP_FAIL);
    check(START_FAILED, 0, ESP_FAIL);
    check(START_TIMEOUT_ONCE, 0, ESP_ERR_TIMEOUT);
    check(FRAME_TIMEOUT, 0, ESP_ERR_TIMEOUT);
    check(WRONG_FORMAT, 0, ESP_ERR_INVALID_SIZE);
    check(WRONG_SIZE, 0, ESP_ERR_INVALID_SIZE);
    check(WRONG_STRIDE, 0, ESP_ERR_INVALID_SIZE);
    check(ALLOC_FAILED, 0, ESP_ERR_NO_MEM);
    check(ENGINE_FAILED, 0, ESP_ERR_NO_MEM);
    check(ENCODE_TIMEOUT, 0, ESP_ERR_TIMEOUT);
    check(OVERSIZE, 0, ESP_ERR_INVALID_RESPONSE);
    check(TRUNCATED, 0, ESP_ERR_INVALID_RESPONSE);
    check(ENGINE_CLOSE_FAILED, 0, ESP_FAIL);
    check(RETURN_FAILED, 0, ESP_FAIL);
    check(DELETE_FAILED, 0, ESP_FAIL);
    check_retained_loan();
    check_preview(NORMAL);
    check_preview(WIDE);
    check_preview_lifecycle();
    check_startup_timeout();
    check_preview_recovery();
    check_live_restart();
    check_preview_failures();
    check_dropped_preview(NORMAL, 1, ESP_ERR_INVALID_STATE);
    check_dropped_preview(NORMAL, 2, ESP_ERR_INVALID_STATE);
    check_dropped_preview(NORMAL, 10, ESP_ERR_INVALID_STATE);
    check_dropped_preview(FRAME_TIMEOUT, 0, ESP_ERR_TIMEOUT);
    assert(run.restarts == 1 && run.gets == 3 && app_camera_last_stage() == APP_CAMERA_NEXT_FRAME);
    check_dropped_preview(WRONG_STRIDE, 0, ESP_ERR_INVALID_SIZE);
    check_dropped_preview(RETURN_FAILED, 0, ESP_FAIL);
    for (int i = 1; i <= 3; ++i) check_failed_shutter(NORMAL, i, ESP_ERR_INVALID_STATE);
    check_failed_shutter(ENCODE_TIMEOUT, 0, ESP_ERR_TIMEOUT);
    check_failed_shutter(TRUNCATED, 0, ESP_ERR_INVALID_RESPONSE);
    check_failed_shutter(DELETE_FAILED, 0, ESP_FAIL);
    puts("Camera checks passed (mock preview, orientation, same-frame shutter, cancellation and cleanup)");
    return 0;
}
