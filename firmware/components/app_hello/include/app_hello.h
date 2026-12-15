// SPDX-License-Identifier: Apache-2.0
// Modified for the Jesnieco source distribution. See the repository NOTICE.
#pragma once

#include <stdbool.h>
#include <stdint.h>
#include "esp_gsp.h"
#include "app_usage.h"

#ifdef __cplusplus
extern "C" {
#endif

/** Opaque UI controller; ownership and threading contracts: ../README.md. */
typedef struct app_hello *app_hello_handle_t;

/** Latest optional board sample. Light ranges from 0 (dark) to 100 (bright).
 * Upper/lower refer to the installed pads, USB connector pointing down. */
typedef struct {
    bool present, motion, upper, lower;
    uint8_t light;
} app_hello_environment_t;

/** LEDs 0..3 top to bottom, then upper and lower pad. Channels are R,G,B. */
typedef struct {
    uint8_t rgb[6][3];
} app_hello_lights_t;

/** Exchange copies from one sampling task, never an ISR. No PIN or action data.
 * A missing board or closed session returns black. See README for timing. */
void app_hello_environment(app_hello_handle_t handle, const app_hello_environment_t *input,
                           app_hello_lights_t *output);

/** Value copy for diagnostics; no pointers into private controller state. */
typedef struct {
    uint32_t count;             /**< Number of published UI updates. */
    bool celebrating;           /**< True when the waveform moves. */
    esp_gsp_err_t last_error;   /**< Most recent callback/setter error, or ESP_GSP_OK. */
} app_hello_snapshot_t;

/** Create the Jesnieco controller for ui; the caller owns *out_handle.
 * ui/out_handle must be non-NULL, and ui must outlive the controller.
 * Returns ESP_GSP_OK or a GSP error; clears *out_handle on failure. */
esp_gsp_err_t app_hello_create(esp_gsp_handle_t ui, app_hello_handle_t *out_handle);

/** Publish a new view from any task, never from an ISR. The strings are
 * copied before return. See README for states and reply limits. */
void app_hello_status(app_hello_handle_t handle, const char *state, const char *text);

/** Optional nonblocking GSP callback on an accepted PIN edit. No key data is passed.
 * Install before showing the keypad. NULL disables feedback. */
void app_hello_set_pin_feedback(app_hello_handle_t handle, void (*feedback)(void));

/** Consume a submitted six-digit PIN. Wipe all seven bytes immediately after use. */
bool app_hello_take_pin(app_hello_handle_t handle, char out[7]);

/** Only the credential owner calls this after verification, then publishes a normal view. */
void app_hello_unlock(app_hello_handle_t handle);

/** One worker consumes lock requests. The display is already covered on touch. */
bool app_hello_take_lock(app_hello_handle_t handle);

/** Read one approval decision: 1 allow once, -1 deny, 0 no new decision. */
int app_hello_take_approval(app_hello_handle_t handle);

/** Consume a request for the next answer segment. */
bool app_hello_take_more(app_hello_handle_t handle);

typedef enum {
    APP_HELLO_CAMERA_IDLE, APP_HELLO_CAMERA_OPEN, APP_HELLO_CAMERA_SHUTTER,
    APP_HELLO_CAMERA_RETAKE, APP_HELLO_CAMERA_UPLOAD, APP_HELLO_CAMERA_CANCEL
} app_hello_camera_action_t;

/** Consume one camera event on the session worker. Only UPLOAD may send a photo. */
app_hello_camera_action_t app_hello_take_camera(app_hello_handle_t handle);

/** True after cancellation, lock or leaving the camera. Does not consume events. */
bool app_hello_camera_cancelled(app_hello_handle_t handle);

/** Canvas or copy error from this session. A normal cancellation returns zero. */
esp_gsp_err_t app_hello_camera_error(app_hello_handle_t handle);

/** Copy a packed 240 x 320 RGB565 preview from the camera worker before returning.
 * False if the preview is no longer valid or the copy cannot be made. */
bool app_hello_camera_frame(app_hello_handle_t handle, const uint16_t *pixels);

typedef enum {
    APP_HELLO_LOADING, APP_HELLO_LOADED, APP_HELLO_UNAVAILABLE, APP_HELLO_LEGACY,
    APP_HELLO_EXPIRED, APP_HELLO_NO_SYNC
} app_hello_usage_state_t;

/** Return a nonzero request ticket only while the dashboard is visible and due. */
uint32_t app_hello_take_usage(app_hello_handle_t handle);

/** Complete a ticket once. A loaded snapshot is copied. Late replies are ignored. */
void app_hello_usage_result(app_hello_handle_t handle, uint32_t ticket,
                            app_hello_usage_state_t state, const app_usage_t *data);

/** Session-bound status polls. Locking invalidates all outstanding tickets. */
uint32_t app_hello_take_team(app_hello_handle_t handle);
void app_hello_team_result(app_hello_handle_t handle, uint32_t ticket,
                           app_hello_usage_state_t state, const app_team_t *data);

/** Optional local-only receipt bound to one issued center poll. */
uint64_t app_hello_team_ack(app_hello_handle_t handle, uint32_t ticket);

/** Copy diagnostics to out_snapshot; both arguments must be non-NULL.
 * Call on the UI loop or after dispatch stops; this is not a cross-thread read.
 * Returns ESP_GSP_OK or ESP_GSP_ERR_INVALID_ARG; output unchanged on error. */
esp_gsp_err_t app_hello_read(app_hello_handle_t handle, app_hello_snapshot_t *out_snapshot);

/** Detach callbacks, release the controller and clear *handle.
 * Quiesce event/timer dispatch first and keep the borrowed ui alive.
 * Returns ESP_GSP_OK or a GSP error; retains the handle if cleanup fails. */
esp_gsp_err_t app_hello_destroy(app_hello_handle_t *handle);

#ifdef __cplusplus
}
#endif
