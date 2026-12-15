// SPDX-License-Identifier: Apache-2.0
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "esp_err.h"
#include "app_usage.h"

#ifdef __cplusplus
extern "C" {
#endif

#define APP_LINK_ERR_UNCONFIGURED ((esp_err_t)0x71001)
#define APP_LINK_ERR_UNAUTHORIZED ((esp_err_t)0x71002)
#define APP_LINK_ERR_RATE_LIMIT   ((esp_err_t)0x71003)
#define APP_LINK_ERR_SERVER       ((esp_err_t)0x71004)
#define APP_LINK_ERR_OFFLINE      ((esp_err_t)0x71005)
#define APP_LINK_ERR_CLOCK        ((esp_err_t)0x71006)
#define APP_LINK_ERR_SILENT       ((esp_err_t)0x71008)
#define APP_LINK_ERR_TRANSPORT    ((esp_err_t)0x71007)
#define APP_LINK_ERR_PIN_STATE    ((esp_err_t)0x71009)
#define APP_LINK_ERR_PENDING      ((esp_err_t)0x7100a)
#define APP_LINK_ERR_LEGACY       ((esp_err_t)0x7100b)
#define APP_LINK_ERR_NO_SYNC      ((esp_err_t)0x7100c)
#define APP_LINK_ERR_NO_TURN      ((esp_err_t)0x7100d)

typedef enum {
    APP_LINK_PREPARE, APP_LINK_CONNECT, APP_LINK_SEND, APP_LINK_WAIT,
    APP_LINK_STATUS, APP_LINK_RECEIVE, APP_LINK_CLEANUP
} app_link_stage_t;

typedef struct {
    app_link_stage_t stage;
    int http;  /**< Zero until a valid response status is received. */
} app_link_turn_t;

/** Only the serialized voice worker may read this after a voice, image, brief or action call.
 * No payload, headers, URLs or credential data. Dashboard polls never change it. */
app_link_turn_t app_link_last_turn(void);

/** Completion runs on a separate task. The snapshot is borrowed for this call only. */
typedef void (*app_link_usage_cb_t)(uint32_t ticket, esp_err_t status, const app_usage_t *snapshot);

/** Start one read-only poll from the session owner. On failure there is no callback. */
esp_err_t app_link_usage_start(uint32_t ticket, app_link_usage_cb_t callback);

/** Same read-only, borrowed snapshot contract as app_link_usage_start. */
typedef void (*app_link_team_cb_t)(uint32_t ticket, esp_err_t status, const app_team_t *snapshot);
esp_err_t app_link_team_start(uint32_t ticket, app_link_team_cb_t callback);

/** Zero reads /center. A nonzero ID marks one new completion seen only in Jesnieco.
 * Same callback lifetime and session requirements as app_link_team_start. */
esp_err_t app_link_center_start(uint32_t ticket, uint64_t ack_id, app_link_team_cb_t callback);

/** Call once after nvs_flash_init(). Success means the STA manager has started. */
esp_err_t app_link_init(void);

/** The station has an IP address. This does not test DNS, TLS or the assistant. */
bool app_link_online(void);

/** Probe the paired server. Serialize all link operations on the voice worker. */
esp_err_t app_link_check(void);

/** On success, needs_setup reports whether a new PIN must be enrolled. */
esp_err_t app_link_pin_status(bool *needs_setup);

/** Submit exactly six ASCII digits. The caller must wipe its PIN after return. */
esp_err_t app_link_unlock(const char *pin, bool enroll);

/** Forget the session before sending a best-effort server lock. */
esp_err_t app_link_lock(void);

/** Copy a 32-character lowercase hex ticket for ask, pause or resume.
 * Serialize on the voice worker. Pass NULL after the call to clear the copy. */
void app_link_set_turn(const char *turn);

/** Request a pause for this ticket. Always forget the local session, even on failure. */
esp_err_t app_link_pause(void);

/** Clear the worker's RAM-only session without making a request. */
void app_link_forget(void);

/** Send 16 kHz mono S16LE samples. Output is NUL-terminated UTF-8 and optional
 * 16 kHz mono S16LE. text_capacity counts bytes including the NUL. */
esp_err_t app_link_ask(const int16_t *input, size_t samples, int16_t *output,
                       size_t capacity_samples, size_t *out_samples,
                       char *text, size_t text_capacity);

/** Send one manually confirmed, borrowed JPEG (at most 256 KiB) for OCR with the active session.
 * A required cancellation predicate stops further writes. Only R/M replies succeed. */
esp_err_t app_link_vision(const uint8_t *jpeg, size_t bytes, bool (*cancel)(void),
                          int16_t *output, size_t capacity_samples, size_t *out_samples,
                          char *text, size_t text_capacity);

/** Request image analysis under the same contract as app_link_vision. No OCR fallback. */
esp_err_t app_link_analyze(const uint8_t *jpeg, size_t bytes, bool (*cancel)(void),
                           int16_t *output, size_t capacity_samples, size_t *out_samples,
                           char *text, size_t text_capacity);

/** Request a read-only briefing. Only a final R reply with nonempty text succeeds. */
esp_err_t app_link_brief(int16_t *output, size_t capacity_samples, size_t *out_samples,
                         char *text, size_t text_capacity);

/** Send "allow", "deny", "poll", "next" or "resume" with the active session.
 * "resume" requires a turn ticket and never resends audio. Output matches ask. */
esp_err_t app_link_action(const char *action, int16_t *output, size_t capacity_samples,
                          size_t *out_samples, char *text, size_t text_capacity);

#ifdef __cplusplus
}
#endif
