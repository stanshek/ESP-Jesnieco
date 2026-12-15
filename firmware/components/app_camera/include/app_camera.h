// SPDX-License-Identifier: Apache-2.0
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include "esp_err.h"

#ifdef __cplusplus
extern "C" {
#endif

typedef struct {
    uint8_t *data; /**< Owned JPEG in sensor orientation. Release after use. */
    size_t size;   /**< Encoded byte count, at most 256 KiB. */
} app_camera_photo_t;

enum {
    APP_CAMERA_PREVIEW_WIDTH = 240,
    APP_CAMERA_PREVIEW_HEIGHT = 320,
    APP_CAMERA_PREVIEW_PIXELS = APP_CAMERA_PREVIEW_WIDTH * APP_CAMERA_PREVIEW_HEIGHT,
};

typedef enum {
    APP_CAMERA_DISCOVERY, APP_CAMERA_OPEN, APP_CAMERA_STREAM, APP_CAMERA_RESTART,
    APP_CAMERA_FIRST_FRAME, APP_CAMERA_NEXT_FRAME, APP_CAMERA_FORMAT,
    APP_CAMERA_RETURN, APP_CAMERA_ENCODE, APP_CAMERA_CLOSE,
} app_camera_stage_t;

/** Read on the owning worker after a failure. Successful cleanup preserves
 * the failing stage. No image or device identifiers are exposed. */
app_camera_stage_t app_camera_last_stage(void);

/** Open only in the unlocked camera view. All operations run serially on
 * the voice worker. Supply a nonblocking lock/cancel predicate. */
esp_err_t app_camera_preview_open(bool (*cancel)(void));

/** Render the next frame to caller-owned packed RGB565. pixels is the
 * capacity in uint16_t units. A failure ends the session. */
esp_err_t app_camera_preview_next(uint16_t *rgb565, size_t pixels, bool (*cancel)(void));

/** True if the last successful preview request had to recover a stalled stream.
 * Invalidate shutter taps from before recovery before publishing this frame. */
bool app_camera_preview_restarted(void);

/** Encode exactly the latest preview frame and close the session. Pass an
 * empty photo. A failed shutter returns no image. */
esp_err_t app_camera_preview_shutter(app_camera_photo_t *photo, bool (*cancel)(void));

/** Discard any pending preview and release the left slot. Safe to repeat. */
esp_err_t app_camera_preview_close(void);

/** Capture once on the authorized voice worker. Pass an empty photo and
 * a cancellation predicate. A failed capture returns no image. */
esp_err_t app_camera_capture(app_camera_photo_t *photo, bool (*cancel)(void));

/** Erase and release an owned JPEG. NULL and an empty photo are safe. */
void app_camera_release(app_camera_photo_t *photo);

#ifdef __cplusplus
}
#endif
