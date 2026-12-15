// SPDX-License-Identifier: Apache-2.0
// Modified for the Jesnieco source distribution. See the repository NOTICE.
#include "app_assistant.h"
#include "app_camera.h"
#include "app_link.h"
#include "app_voice.h"
#include "bsp/esp_mosaico.h"
#include "driver/gpio.h"
#include "esp_heap_caps.h"
#include "esp_iris.h"
#include "esp_random.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "freertos/task.h"
#include "mbedtls/platform_util.h"
#include "nvs.h"
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#if CONFIG_ESP_IRIS_TRANSPORT_TCP
#error Device enrollment is USB-only
#endif

enum { VOICE_RATE = 16000, IN_SAMPLES = VOICE_RATE * 15, OUT_SAMPLES = VOICE_RATE * 25, SERVICE = 0x4e59 };
static const char *const views[] = {"wifi","setup","check","ready","record","think","speak","reply","error",
                                    "pin","pin_set","pin_busy","pin_error","pin_wait","pin_blocked","approve","more",
                                    "preview","review","reading"};
enum { WIFI, SETUP, CHECK, READY, RECORD, THINK, SPEAK, REPLY, ERROR_VIEW,
       PIN, PIN_SET, PIN_BUSY, PIN_ERROR, PIN_WAIT, PIN_BLOCKED, APPROVE, MORE, PREVIEW, REVIEW, READING };
enum { IDLE_MS = 15 * 60 * 1000, RETRY_MS = 8000, RETRY_PIN_MS = 60000 };
enum { PIN_PULSE_PERCENT = 32, PIN_PULSE_US = 24000 };
enum { PHOTO_TIMEOUT_MS = 45000, PREVIEW_INTERVAL_MS = 140, CAMERA_POLL_MS = 20, CAMERA_GUARD_MS = 300 };
enum { CAMERA_REOPEN_MS = 500 };
extern const uint8_t clip_begin[] asm("_binary_selftest_pcm_start");
extern const uint8_t clip_end[] asm("_binary_selftest_pcm_end");

/* The worker owns the screen state and audio buffers. The USB service can only
 * replace a complete pair, request a fixed synthetic diagnostic or read counters. */
static struct {
    app_hello_handle_t ui;
    esp_timer_handle_t pulse_timer;
    atomic_bool pulsing;
    SemaphoreHandle_t serial;
    int16_t *in, *out;
    char text[1025];
    atomic_uint view, sent, played, attempts;
    atomic_uint usage_ok, team_ok;
    atomic_int usage_err, team_err;
    atomic_uint poll_started_ms, usage_ms, team_ms, poll_start_fail, poll_block;
    atomic_int reason;
    _Atomic(const char *) camera_fault; // Only fixed stage names, never user content.
    atomic_int camera_http;
    atomic_bool paired_now, probe, usage_busy;
    bool must_lock, stopped, vision_more;
    /* Worker-only. A ticket identifies one undelivered voice answer. It is
     * never a login, a dashboard ticket, or permission to submit audio. */
    char turn[33];
    bool resuming;
    size_t deferred_samples;
    int64_t last_use, camera_until;
} device;

static void show(unsigned state, const char *text)
{
    atomic_store(&device.view, state);
    app_hello_status(device.ui, views[state], text ? text : "");
}

static bool pressed(void) { return gpio_get_level(BSP_BUTTON_AI_GPIO) == 0; }
static int64_t now_ms(void) { return esp_timer_get_time() / 1000; }
static void wait_ms(unsigned ms) { vTaskDelay(pdMS_TO_TICKS(ms)); }

/* GSP starts the pulse, the timer task stops it. Keep BSP writes serialized
 * and never extend a pulse or queue vibrations behind a fast typist. */
static void stop_pulse(void *unused)
{
    (void)unused;
    if (bsp_motor_set(false) != ESP_OK) {
        ESP_ERROR_CHECK_WITHOUT_ABORT(bsp_motor_set(false));
        return; /* Leave further pulses disabled after a stop failure. */
    }
    atomic_store(&device.pulsing, false);
}

static void pulse_pin(void)
{
    if (atomic_exchange(&device.pulsing, true)) return;
    if (bsp_motor_set_strength(PIN_PULSE_PERCENT) != ESP_OK ||
        esp_timer_start_once(device.pulse_timer, PIN_PULSE_US) != ESP_OK) {
        stop_pulse(NULL);
    }
}

static void init_pin_feedback(void)
{
    const esp_timer_create_args_t timer = {.callback = stop_pulse, .name = "pin_pulse"};
    if (bsp_motor_init() == ESP_OK && esp_timer_create(&timer, &device.pulse_timer) == ESP_OK) {
        app_hello_set_pin_feedback(device.ui, pulse_pin);
    }
}

static esp_err_t store_pair(const esp_iris_rpc_request_t *r)
{
    /* Exactly one 64-character key, then a verified Tailscale DNS name.
     * A failed update must never cause an existing key to go to a new host. */
    if (r->payload_size < 73 || r->payload_size > 317) return ESP_ERR_INVALID_SIZE;
    char *pair = calloc(r->payload_size + 2, 1);
    if (!pair) return ESP_ERR_NO_MEM;
    memcpy(pair, r->payload, 64);
    char *host = pair + 65;
    memcpy(host, r->payload + 64, r->payload_size - 64);
    size_t n = strlen(host);
    esp_err_t result = ESP_ERR_INVALID_ARG;
    if (strspn(pair,"0123456789abcdef") == 64 && n == r->payload_size - 64 &&
        n > 7 && !strcmp(host + n - 7, ".ts.net") &&
        strspn(host, "abcdefghijklmnopqrstuvwxyz0123456789.-") == n) {
        if (xSemaphoreTake(device.serial, pdMS_TO_TICKS(150)) == pdTRUE) {
            nvs_handle_t file;
            result = nvs_open("jesniecov1", NVS_READWRITE, &file);
            if (result == ESP_OK) {
                result = nvs_set_blob(file, "pair", pair, r->payload_size + 2);
                if (result == ESP_OK) result = nvs_commit(file);
                nvs_close(file);
            }
            if (result == ESP_OK) {
                app_link_forget();
                atomic_store(&device.paired_now, true);
            }
            xSemaphoreGive(device.serial);
        } else result = ESP_ERR_TIMEOUT;
    }
    mbedtls_platform_zeroize(pair,r->payload_size+2);
    free(pair);
    return result;
}

static esp_err_t health_reply(uint8_t *buf, size_t cap, size_t *size)
{
    unsigned view = atomic_load(&device.view);
    /* Only transport diagnostics, never dashboard contents or credentials. */
    char polls[208] = "";
    if (view == READY) {
        int len = snprintf(polls, sizeof(polls), ",\"usage_ok\":%u,\"team_ok\":%u,"
                           "\"usage_err\":%d,\"team_err\":%d,\"usage_ms\":%u,\"team_ms\":%u,"
                           "\"poll_start_fail\":%u,\"poll_block\":%u",
                           atomic_load(&device.usage_ok), atomic_load(&device.team_ok),
                           atomic_load(&device.usage_err), atomic_load(&device.team_err),
                           atomic_load(&device.usage_ms), atomic_load(&device.team_ms),
                           atomic_load(&device.poll_start_fail), atomic_load(&device.poll_block));
        if (len < 0 || (size_t)len >= sizeof(polls)) return ESP_ERR_INVALID_SIZE;
    }
    const char *stage = atomic_load(&device.camera_fault);
    int n = snprintf((char *)buf, cap, "{\"view\":\"%s\",\"wifi\":%d,\"err\":%d,\"sent\":%u,"
                     "\"played\":%u,\"attempts\":%u,\"cam\":\"%s\",\"http\":%d%s}",
                     views[view], app_link_online(), atomic_load(&device.reason),
                     atomic_load(&device.sent), atomic_load(&device.played), atomic_load(&device.attempts),
                     stage ? stage : "", atomic_load(&device.camera_http), polls);
    if (n < 0 || (size_t)n >= cap) return ESP_ERR_INVALID_SIZE;
    *size = (size_t)n;
    return ESP_OK;
}

static esp_err_t admin_rpc(const esp_iris_rpc_request_t *r, uint8_t *buf,
                           size_t cap, size_t *size, void *ctx)
{
    (void)ctx;
    if (cap < 160) return ESP_ERR_INVALID_SIZE;
    if (r->method_id == 1) {
        esp_err_t result = store_pair(r);
        if (result != ESP_OK) return result;
    } else if (r->payload_size) return ESP_ERR_INVALID_SIZE;
    else if (r->method_id == 3) {
        unsigned v = atomic_load(&device.view);
        if (v != READY && v != REPLY) return ESP_ERR_INVALID_STATE;
        atomic_store(&device.probe, true);
    }
    return health_reply(buf, cap, size);
}

static const char *failure(esp_err_t e)
{
    switch(e) {
    case APP_LINK_ERR_CLOCK: return "正在校准时间，请检查网络";
    case APP_LINK_ERR_UNAUTHORIZED: return "请在 Bridge 开启 PIN 设置";
    case APP_LINK_ERR_RATE_LIMIT: return "问得太快了，请稍后再试";
    case APP_LINK_ERR_OFFLINE: return "网络已断开，正在重连";
    case APP_LINK_ERR_SILENT: return "没听清，请再说一次";
    case APP_LINK_ERR_SERVER: return "语音服务忙，请稍后再试";
    case APP_LINK_ERR_UNCONFIGURED: return "请连接 Bridge 完成配对";
    case ESP_ERR_TIMEOUT: return "连接超时，正在重试";
    default: return "暂时连不上 Bridge，正在重试";
    }
}

static void wipe_reply(void)
{
    device.deferred_samples = 0;
    mbedtls_platform_zeroize(device.out, OUT_SAMPLES * 2);
    mbedtls_platform_zeroize(device.text, sizeof(device.text));
}

static void discard_turn(void)
{
    if (device.deferred_samples) wipe_reply();
    device.resuming = false;
    mbedtls_platform_zeroize(device.turn, sizeof(device.turn));
}

static void new_turn(void)
{
    static const char hex[] = "0123456789abcdef";
    uint8_t bytes[16];
    discard_turn();
    esp_fill_random(bytes, sizeof(bytes));
    for (size_t i = 0; i < sizeof(bytes); ++i) {
        device.turn[2*i] = hex[bytes[i] >> 4];
        device.turn[2*i+1] = hex[bytes[i] & 15];
    }
    mbedtls_platform_zeroize(bytes, sizeof(bytes));
}

/* Only the voice worker owns session state. Touch immediately masks the screen.
 * Recheck before sending a recording and before emitting any reply or sound. */
static bool should_lock(void)
{
    /* A manual lock or replacement pairing wins even if a timeout or failed
     * poll has already set must_lock. Never send a ticket to a new host. */
    if (app_hello_take_lock(device.ui) || atomic_load(&device.paired_now)) {
        discard_turn();
        device.must_lock = true;
    } else if (now_ms() - device.last_use >= IDLE_MS ||
               (device.turn[0] && !app_link_online())) {
        device.must_lock = true;
    }
    return device.must_lock;
}

static bool recording(void) { return !should_lock() && pressed(); }

static bool cancel_speech(void)
{
    if (should_lock() || pressed()) device.stopped = true;
    return device.stopped;
}

static void lock_now(void)
{
    show(PIN_BUSY, NULL);
    device.vision_more = false;
    device.resuming = false;
    atomic_store(&device.probe, false);
    wipe_reply();
    mbedtls_platform_zeroize(device.in, IN_SAMPLES * 2);
    xSemaphoreTake(device.serial, portMAX_DELAY);
    (void)should_lock();  // Pairing or a manual lock may have won the mutex.
    if (!app_link_online()) {
        app_link_forget();
    } else if (device.turn[0]) {
        app_link_set_turn(device.turn);
        (void)app_link_pause();
        app_link_set_turn(NULL);
    } else {
        (void)app_link_lock();
    }
    xSemaphoreGive(device.serial);
    device.must_lock = false;
    /* unlock() opens the keypad after checking enrollment, once only. */
}

/* A printed instruction is just text. Neither a photo nor its continuation
 * can turn into an agent action, an approval event or an agent poll. */
static esp_err_t present_reply(esp_err_t result, size_t output, bool vision)
{
    device.vision_more = false;
    /* Even an approval arriving exactly at expiry must take the hard-lock
     * path. Approval decisions are never candidates for replay. */
    if (result == ESP_OK && device.text[0] == 'A') discard_turn();
    if (result == ESP_OK && !should_lock()) {
        char kind = device.text[0];
        const char *body = device.text + 1;
        if (vision && ((kind != 'R' && kind != 'M') || !body[0])) {
            result = ESP_ERR_INVALID_RESPONSE;
        } else if (kind == 'A') {
            show(APPROVE,body);
        } else if (kind == 'W') {
            show(THINK,NULL);
        } else if (kind == 'R' || kind == 'M' || kind == 'Q') {
            if (device.resuming && output) {
                /* Reuse the existing Continue button. The first tap plays
                 * this segment locally, never issuing a remote "next". */
                device.deferred_samples = output;
                show(MORE, body);
                return ESP_OK;
            }
            if (output) {
                show(SPEAK,body);
                device.stopped = false;
                esp_err_t err = app_voice_play(device.out,output,cancel_speech);
                if (err != ESP_OK) atomic_store(&device.reason,err);
                else if (!device.stopped) atomic_fetch_add(&device.played,1);
            }
            if (!should_lock()) {
                device.vision_more = vision && kind == 'M';
                show(kind == 'M' ? MORE : REPLY,body);
                discard_turn();
            }
        } else {
            result = ESP_ERR_INVALID_RESPONSE;
        }
    }
    wipe_reply();
    return result;
}

static void play_deferred(void)
{
    if (should_lock() || !device.deferred_samples) return;
    size_t samples = device.deferred_samples;
    device.deferred_samples = 0;
    device.resuming = false;
    (void)present_reply(ESP_OK, samples, false);
}

static esp_err_t exchange(const char *action, size_t samples)
{
    size_t output = 0;
    bool resume = action && !strcmp(action, "resume");
    bool poll = action && !strcmp(action, "poll");
    if (!resume && !poll) discard_turn();
    if (should_lock()) return ESP_OK;
    if (resume && !device.turn[0]) return APP_LINK_ERR_NO_TURN;
    show(THINK, NULL);
    xSemaphoreTake(device.serial,portMAX_DELAY);
    if (should_lock()) {
        xSemaphoreGive(device.serial);
        return ESP_OK;
    }
    if (!action) new_turn();
    if (resume) device.resuming = true;
    if (!action || resume) app_link_set_turn(device.turn);
    esp_err_t result = action ?
        app_link_action(action,device.out,OUT_SAMPLES,&output,device.text,sizeof(device.text)) :
        app_link_ask(device.in,samples,device.out,OUT_SAMPLES,&output,device.text,sizeof(device.text));
    if (!action || resume) app_link_set_turn(NULL);
    xSemaphoreGive(device.serial);
    if (!action) mbedtls_platform_zeroize(device.in, IN_SAMPLES * 2);
    if (!action && result == ESP_OK) atomic_fetch_add(&device.sent,1);
    bool vision = action && !strcmp(action,"next") && device.vision_more;
    result = present_reply(result,output,vision);
    if (result != ESP_OK && !should_lock()) {
        /* A lost reply after upload may already represent a running turn.
         * Recover only by ticket, never by replaying the original audio. */
        bool uncertain = result == ESP_ERR_TIMEOUT || result == APP_LINK_ERR_TRANSPORT ||
                         result == APP_LINK_ERR_OFFLINE;
        if (poll || (uncertain && (resume || (!action && app_link_last_turn().stage >= APP_LINK_WAIT)))) {
            device.must_lock = true;
        } else {
            discard_turn();
        }
    }
    return result;
}

/* The camera owns the foreground until explicit upload, cancellation or timeout.
 * Local preview and retakes never renew the PIN session. */
static bool camera_stopped(void)
{
    return should_lock() || now_ms() >= device.camera_until || !app_link_online() ||
           app_hello_camera_cancelled(device.ui);
}

static bool wait_camera(unsigned duration_ms)
{
    for (unsigned elapsed = 0; elapsed < duration_ms; elapsed += CAMERA_POLL_MS) {
        if (camera_stopped()) return false;
        wait_ms(CAMERA_POLL_MS);
    }
    return !camera_stopped();
}

static esp_err_t open_preview(void)
{
    // Let GSP paint the waiting view and release the previous canvas before
    // the DVP driver allocates its large DMA buffers. Remain cancellable.
    if (!wait_camera(PREVIEW_INTERVAL_MS)) return ESP_ERR_INVALID_STATE;
    esp_err_t err = app_camera_preview_open(camera_stopped);
    if (err == ESP_OK) return ESP_OK;
    // A transient bus/open failure may clear after the failed session has
    // released the slot. Never reopen on missing hardware or failed cleanup.
    const app_camera_stage_t stage = app_camera_last_stage();
    bool retry = (stage == APP_CAMERA_DISCOVERY && err == ESP_FAIL) ||
                 (stage == APP_CAMERA_OPEN && (err == ESP_FAIL || err == ESP_ERR_TIMEOUT ||
                                              err == ESP_ERR_NOT_FOUND)) ||
                 (stage == APP_CAMERA_STREAM && (err == ESP_FAIL || err == ESP_ERR_TIMEOUT));
    if (!retry) return err;
    if (!wait_camera(CAMERA_REOPEN_MS)) return ESP_ERR_INVALID_STATE;
    return app_camera_preview_open(camera_stopped);
}

static esp_err_t preview_photo(app_camera_photo_t *photo, bool *display_failed)
{
    /* The same worker owns the microphone and camera. Reuse its idle PSRAM
     * scratch space, never the stack. The UI copies each accepted frame. */
    _Static_assert(APP_CAMERA_PREVIEW_PIXELS <= (int)IN_SAMPLES, "preview exceeds scratch space");
    uint16_t *pixels = (uint16_t *)device.in;
    device.camera_until = now_ms() + PHOTO_TIMEOUT_MS;
    show(PREVIEW, NULL);
    atomic_store(&device.probe, false);
    esp_err_t err = open_preview();
    int64_t shutter_after = 0;
    int64_t next_frame = 0;
    while (err == ESP_OK && !camera_stopped()) {
        app_hello_camera_action_t action = app_hello_take_camera(device.ui);
        if (action == APP_HELLO_CAMERA_SHUTTER && shutter_after && now_ms() >= shutter_after && !camera_stopped()) {
            /* The driver encodes the last published frame and closes the
             * stream. Do not fetch another frame between shutter and review. */
            err = app_camera_preview_shutter(photo, camera_stopped);
            break;
        }
        if (action != APP_HELLO_CAMERA_IDLE) break;
        if (now_ms() >= next_frame) {
            next_frame = now_ms() + PREVIEW_INTERVAL_MS;
            err = app_camera_preview_next(pixels, APP_CAMERA_PREVIEW_PIXELS, camera_stopped);
            if (err != ESP_OK || camera_stopped()) break;
            if (app_camera_preview_restarted() && shutter_after) {
                // A tap on a frozen view must never capture a later subject.
                // Reset pending inputs without renewing the session deadline.
                show(PREVIEW, NULL);
                shutter_after = 0;
                next_frame = now_ms() + PREVIEW_INTERVAL_MS;
            }
            if (!app_hello_camera_frame(device.ui, pixels)) {
                *display_failed = true;
                err = ESP_ERR_INVALID_STATE;
                break;
            }
            if (!shutter_after) shutter_after = now_ms() + CAMERA_GUARD_MS;
        }
        wait_ms(CAMERA_POLL_MS);
    }
    esp_err_t closed = app_camera_preview_close();
    if (closed != ESP_OK) *display_failed = false;
    mbedtls_platform_zeroize(pixels, APP_CAMERA_PREVIEW_PIXELS * sizeof(*pixels));
    return closed == ESP_OK ? err : closed;
}

static app_hello_camera_action_t review_photo(void)
{
    show(REVIEW, NULL);
    const int64_t started = now_ms();
    device.camera_until = started + PHOTO_TIMEOUT_MS;
    while (!camera_stopped()) {
        app_hello_camera_action_t action = app_hello_take_camera(device.ui);
        if (action == APP_HELLO_CAMERA_UPLOAD && now_ms() - started < CAMERA_GUARD_MS)
            return APP_HELLO_CAMERA_CANCEL;
        if (action != APP_HELLO_CAMERA_IDLE) return action;
        wait_ms(CAMERA_POLL_MS);
    }
    return APP_HELLO_CAMERA_CANCEL;
}

static esp_err_t upload_photo(app_camera_photo_t *photo)
{
    size_t count = 0;
    esp_err_t err = ESP_OK;
    xSemaphoreTake(device.serial, portMAX_DELAY);
    bool send = !camera_stopped();
    if (send) {
        show(READING, NULL);
        device.last_use = now_ms();
        err = app_link_analyze(photo->data, photo->size, should_lock, device.out, OUT_SAMPLES,
                               &count, device.text, sizeof(device.text));
    }
    xSemaphoreGive(device.serial);
    app_camera_release(photo);
    if (send) return present_reply(err, count, true);
    if (!should_lock()) show(READY, NULL);
    return ESP_OK;
}

static void reset_diagnostics(void)
{
    atomic_store(&device.camera_fault, NULL);
    atomic_store(&device.camera_http, 0);
    atomic_store(&device.reason, ESP_OK);
}

static bool keep_camera_error(unsigned state, int64_t forget)
{
    return state == ERROR_VIEW && atomic_load(&device.camera_fault) && now_ms() < forget;
}

static void show_camera_error(esp_err_t err, bool display_failed)
{
    atomic_store(&device.reason, err);
    const app_camera_stage_t stage = app_camera_last_stage();
    if (stage == APP_CAMERA_DISCOVERY && err == ESP_ERR_NOT_FOUND) {
        atomic_store(&device.camera_fault, "未找到摄像头");
        show(ERROR_VIEW, "未找到摄像头，请关机检查左槽");
        return;
    }
    const char *where = "相机";
    switch (stage) {
    case APP_CAMERA_DISCOVERY: where = "相机初始化"; break;
    case APP_CAMERA_OPEN: where = "打开相机"; break;
    case APP_CAMERA_STREAM: where = "启动取景"; break;
    case APP_CAMERA_RESTART: where = "恢复取景"; break;
    case APP_CAMERA_FIRST_FRAME: where = "相机首帧"; break;
    case APP_CAMERA_NEXT_FRAME: where = "相机取景"; break;
    case APP_CAMERA_FORMAT: where = "画面格式"; break;
    case APP_CAMERA_RETURN: where = "归还画面"; break;
    case APP_CAMERA_ENCODE: where = "照片编码"; break;
    case APP_CAMERA_CLOSE: where = "关闭相机"; break;
    }
    if (display_failed) where = "显示取景画面";
    atomic_store(&device.camera_fault, where);
    const char *why = err == ESP_ERR_TIMEOUT ? "超时" :
                      err == ESP_ERR_NO_MEM ? "内存不足" :
                      stage == APP_CAMERA_FORMAT ? "不支持" :
                      err == ESP_ERR_INVALID_SIZE &&
                      (stage == APP_CAMERA_FIRST_FRAME || stage == APP_CAMERA_NEXT_FRAME) ? "不完整" :
                      "失败";
    char message[96];
    snprintf(message, sizeof(message), "%s%s (%d)%s", where, why, (int)err,
             stage == APP_CAMERA_STREAM && !display_failed && err == ESP_ERR_TIMEOUT ?
             "\n请断电关机 10 秒再开机" : "");
    show(ERROR_VIEW, message);
}

static void show_analysis_error(esp_err_t err, bool next)
{
    const app_link_turn_t turn = app_link_last_turn();
    const char *where = next ? "准备续读" : "准备照片";
    switch (turn.stage) {
    case APP_LINK_PREPARE: break;
    case APP_LINK_CONNECT: where = "连接服务"; break;
    case APP_LINK_SEND: where = next ? "发送续读请求" : "上传照片"; break;
    case APP_LINK_WAIT: where = next ? "等待续读" : "等待分析"; break;
    case APP_LINK_STATUS: where = next ? "续读服务" : "分析服务"; break;
    case APP_LINK_RECEIVE: where = next ? "接收续读" : "接收结果"; break;
    case APP_LINK_CLEANUP: where = "关闭连接"; break;
    }
    atomic_store(&device.camera_http, turn.http);
    atomic_store(&device.camera_fault, where);
    char message[96];
    if (err == APP_LINK_ERR_LEGACY) {
        show(ERROR_VIEW, "请更新 Bridge 图像服务");
    } else if (err == APP_LINK_ERR_RATE_LIMIT) {
        show(ERROR_VIEW, "请完成当前对话后再拍照");
    } else if (turn.stage == APP_LINK_STATUS && turn.http) {
        const char *why = turn.http == 400 ? (next ? "续读请求被拒" : "照片请求被拒") :
                          turn.http == 413 ? "请求过大" :
                          turn.http == 503 ? "服务不可用" :
                          turn.http == 504 ? "网关超时" : "请求失败";
        snprintf(message, sizeof(message), "%s\nHTTP %d", why, turn.http);
        show(ERROR_VIEW, message);
    } else {
        const char *why = err == ESP_ERR_TIMEOUT ? "超时" :
                          err == APP_LINK_ERR_OFFLINE ? "时网络断开" :
                          err == APP_LINK_ERR_CLOCK ? "时校时失败" :
                          err == ESP_ERR_NO_MEM ? "时内存不足" :
                          err == ESP_ERR_INVALID_SIZE ? "长度异常" :
                          err == ESP_ERR_INVALID_RESPONSE ? "格式异常" : "失败";
        snprintf(message, sizeof(message), "%s%s\n错误码 %d", where, why, (int)err);
        show(ERROR_VIEW, message);
    }
}

static esp_err_t read_photo(void)
{
    discard_turn();
    while (!should_lock()) {
        app_camera_photo_t photo = {0};
        bool display_failed = false;
        esp_err_t err = preview_photo(&photo, &display_failed);
        app_hello_camera_action_t decision = APP_HELLO_CAMERA_CANCEL;
        if (err == ESP_OK && photo.data && photo.size && !camera_stopped()) {
            decision = review_photo();
            if (decision == APP_HELLO_CAMERA_UPLOAD) return upload_photo(&photo);
        }
        app_camera_release(&photo);
        if (should_lock()) break;
        if (decision == APP_HELLO_CAMERA_RETAKE && !camera_stopped()) continue;
        const esp_err_t canvas_error = app_hello_camera_error(device.ui);
        if (canvas_error != ESP_OK) {
            show_camera_error(canvas_error, true);
        } else if (err != ESP_OK && !camera_stopped()) {
            show_camera_error(err, display_failed);
        } else show(READY, NULL);
        break;
    }
    return ESP_OK;
}

static esp_err_t ask(bool synthetic)
{
    discard_turn();
    atomic_fetch_add(&device.attempts,1);
    size_t samples = 0;
    if (synthetic) {
        size_t bytes = (size_t)(clip_end - clip_begin);
        if (bytes > IN_SAMPLES * 2) return ESP_ERR_INVALID_SIZE;
        memcpy(device.in,clip_begin,bytes);
        samples = bytes / 2;
    } else {
        show(RECORD, NULL);
        esp_err_t err = app_voice_record(device.in, IN_SAMPLES, &samples, recording);
        if (should_lock() || err != ESP_OK || samples < VOICE_RATE / 4) {
            mbedtls_platform_zeroize(device.in, IN_SAMPLES * 2);
            if (!device.must_lock) {
                atomic_store(&device.reason,err == ESP_OK ? ESP_ERR_INVALID_SIZE : err);
                show(ERROR_VIEW,err == ESP_OK ? "请按住 AI 键说完再松开" : "录音失败，请重试");
            }
            return ESP_OK;
        }
    }
    return exchange(NULL, samples);
}

static void wait_pin(void)
{
    int64_t retry = now_ms() + RETRY_PIN_MS;
    int seconds = 0;
    while (now_ms() < retry) {
        int left = (int)((retry - now_ms() + 999)/1000);
        if (left != seconds) {
            char text[12];
            snprintf(text,sizeof(text),"%d",left);
            show(PIN_WAIT,text);
            seconds = left;
        }
        wait_ms(125);
    }
}

/* PIN digits exist only during an entry and a single authenticated TLS request. */
static bool unlock(void)
{
    reset_diagnostics();
    bool enroll = false;
    xSemaphoreTake(device.serial,portMAX_DELAY);
    esp_err_t err = app_link_pin_status(&enroll);
    xSemaphoreGive(device.serial);
    if (err != ESP_OK) {
        atomic_store(&device.reason,err);
        show(PIN_BLOCKED, failure(err));
        return false;
    }
    if (enroll) discard_turn();
    show(enroll ? PIN_SET : PIN,NULL);
    while (app_link_online() && !atomic_load(&device.paired_now)) {
        wait_ms(35);
        char pin[7] = {0};
        if (!app_hello_take_pin(device.ui,pin)) continue;
        show(PIN_BUSY,NULL);
        xSemaphoreTake(device.serial,portMAX_DELAY);
        err = atomic_load(&device.paired_now) ? APP_LINK_ERR_PIN_STATE : app_link_unlock(pin,enroll);
        mbedtls_platform_zeroize(pin,sizeof(pin));
        xSemaphoreGive(device.serial);
        atomic_store(&device.reason,err);
        if (err == ESP_OK) {
            device.last_use = now_ms();
            app_hello_unlock(device.ui);
            if (!device.turn[0]) show(READY,NULL);
            return true;
        }
        if (err == APP_LINK_ERR_UNAUTHORIZED && !enroll) {
            show(PIN_ERROR,NULL);
        } else if (err == APP_LINK_ERR_RATE_LIMIT) {
            wait_pin();
            show(PIN,NULL);
        } else {
            show(PIN_BLOCKED,err == APP_LINK_ERR_PIN_STATE ? "正在更新锁屏状态" : failure(err));
            return false;
        }
    }
    return false;
}

/* The read-only task can neither mutate the login nor drive voice/approval. */
static app_hello_usage_state_t dashboard_status(esp_err_t status)
{
    app_hello_usage_state_t state = APP_HELLO_UNAVAILABLE;
    if (status == ESP_OK) state = APP_HELLO_LOADED;
    else if (status == APP_LINK_ERR_PENDING) state = APP_HELLO_LOADING;
    else if (status == APP_LINK_ERR_LEGACY) state = APP_HELLO_LEGACY;
    else if (status == APP_LINK_ERR_NO_SYNC) state = APP_HELLO_NO_SYNC;
    else if (status == APP_LINK_ERR_UNAUTHORIZED || status == APP_LINK_ERR_PIN_STATE)
        state = APP_HELLO_EXPIRED;
    return state;
}

static void usage_done(uint32_t ticket, esp_err_t status, const app_usage_t *data)
{
    atomic_store(&device.usage_err, status);
    atomic_store(&device.usage_ms, (unsigned)now_ms() - atomic_load(&device.poll_started_ms));
    if (status == ESP_OK && data) atomic_fetch_add(&device.usage_ok, 1);
    app_hello_usage_result(device.ui, ticket, dashboard_status(status), data);
    atomic_store(&device.usage_busy, false);
}

static void team_done(uint32_t ticket, esp_err_t status, const app_team_t *data)
{
    atomic_store(&device.team_err, status);
    atomic_store(&device.team_ms, (unsigned)now_ms() - atomic_load(&device.poll_started_ms));
    if (status == ESP_OK && data) atomic_fetch_add(&device.team_ok, 1);
    app_hello_team_result(device.ui, ticket, dashboard_status(status), data);
    atomic_store(&device.usage_busy, false);
}

static void poll_dashboard(void)
{
    if (atomic_load(&device.usage_busy)) return;
    uint32_t ticket = app_hello_take_usage(device.ui);
    bool team = !ticket;
    if (team) ticket = app_hello_take_team(device.ui);
    if (!ticket) return;
    atomic_store(&device.usage_busy, true);
    xSemaphoreTake(device.serial, portMAX_DELAY);
    atomic_store(&device.poll_block, heap_caps_get_largest_free_block(MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT));
    atomic_store(&device.poll_started_ms, (unsigned)now_ms());
    esp_err_t status = atomic_load(&device.paired_now) ? APP_LINK_ERR_PIN_STATE :
                       team ? app_link_center_start(ticket, app_hello_team_ack(device.ui, ticket), team_done) :
                       app_link_usage_start(ticket, usage_done);
    xSemaphoreGive(device.serial);
    if (status != ESP_OK) {
        atomic_fetch_add(&device.poll_start_fail, 1);
        if (team) team_done(ticket, status, NULL);
        else usage_done(ticket, status, NULL);
    }
}

/* Called exactly once after a successful PIN entry. A missing or obsolete
 * ticket is not a failed PIN and must not send the user back to the keypad. */
static int64_t resume_turn(void)
{
    esp_err_t err = exchange("resume", 0);
    if (err == ESP_OK || device.must_lock) return now_ms() + 45000;
    atomic_store(&device.reason, err);
    if (err == APP_LINK_ERR_UNAUTHORIZED || err == APP_LINK_ERR_PIN_STATE) {
        device.must_lock = true;
    } else {
        show(ERROR_VIEW, err == APP_LINK_ERR_NO_TURN ? "上次的任务已过期" :
                         err == APP_LINK_ERR_LEGACY ? "请更新 Bridge 服务" : "上次的任务无法恢复");
    }
    return now_ms() + 3300;
}

static void run(void *unused)
{
    (void)unused;
    init_pin_feedback();
    bool open = false, armed = false;
    int64_t retry_at = 0, forget = 0;
    for (;;) {
        wait_ms(35);
        if (open && should_lock()) {
            lock_now();
            open = false;
            armed = false;
            retry_at = 0;
        }
        /* While open, leave pairing changes pending for should_lock(). */
        if (!open && atomic_exchange(&device.paired_now,false)) {
            discard_turn();
            retry_at = 0;
        }
        unsigned state = atomic_load(&device.view);
        if (!app_link_online()) {
            if (!open && state != PIN_BLOCKED)
                show(PIN_BLOCKED,"正在连接网络，请检查 Wi-Fi");
            // A new offline event must not hide the upload fault on the next tick.
            if (open && state != WIFI && !keep_camera_error(state, forget)) {
                if (state == APPROVE || state == THINK) device.must_lock = true;
                else show(WIFI,NULL);
            }
            armed = false;
            retry_at = 0;
            continue;
        }
        if (!open) {
            if (now_ms() < retry_at) continue;
            open = unlock();
            if (open && device.turn[0]) forget = resume_turn();
            retry_at = now_ms()+RETRY_MS;
            armed = false;
            continue;
        }
        if (state == WIFI || ((state == REPLY || state == ERROR_VIEW) && now_ms() > forget))
            show(READY,NULL);
        const char *action = NULL;
        if (state == THINK) {
            action = "poll";
        } else if (state == APPROVE) {
            int decision = app_hello_take_approval(device.ui);
            if (!decision) continue;
            action = decision > 0 ? "allow" : "deny";
        } else if (state == MORE && app_hello_take_more(device.ui)) {
            if (device.deferred_samples) {
                armed = false;
                play_deferred();
                forget = now_ms() + 45000;
                continue;
            }
            action = "next";
        }
        app_hello_camera_action_t camera = state == READY ?
            app_hello_take_camera(device.ui) : APP_HELLO_CAMERA_IDLE;
        if (camera != APP_HELLO_CAMERA_IDLE && camera != APP_HELLO_CAMERA_OPEN) {
            armed = false;
            continue;
        }
        bool capture = camera == APP_HELLO_CAMERA_OPEN;
        bool test = atomic_exchange(&device.probe,false);
        if (!action && !test && !capture) {
            if (!pressed()) {
                armed = true;
                if (state == READY || state == REPLY || state == MORE) poll_dashboard();
                continue;
            }
            if (!armed) continue;
            wait_ms(40);
            if (!pressed() || should_lock()) continue;
        }
        armed = false;
        if (state != THINK && !capture) device.last_use = now_ms();
        reset_diagnostics();
        bool vision = capture || (device.vision_more && action && !strcmp(action,"next"));
        esp_err_t err = capture ? read_photo() : action ? exchange(action,0) : ask(test);
        if (device.must_lock) continue;
        if (err != ESP_OK) {
            atomic_store(&device.reason,err);
            if (err == APP_LINK_ERR_UNAUTHORIZED || err == APP_LINK_ERR_PIN_STATE ||
                (action && strcmp(action,"next"))) {
                device.must_lock = true;
                continue;
            }
            if (vision) show_analysis_error(err, !capture);
            else show(ERROR_VIEW,failure(err));
        }
        forget = now_ms() + (atomic_load(&device.view) == ERROR_VIEW ? (vision ? 8000 : 3300) :
                             45000);
    }
}

esp_err_t app_assistant_start(app_hello_handle_t ui)
{
    device.ui = ui;
    show(PIN_BLOCKED,"正在连接网络");
    device.serial = xSemaphoreCreateMutex();
    device.in = heap_caps_malloc(IN_SAMPLES * 2,MALLOC_CAP_SPIRAM|MALLOC_CAP_8BIT);
    device.out = heap_caps_malloc(OUT_SAMPLES * 2,MALLOC_CAP_SPIRAM|MALLOC_CAP_8BIT);
    if (!device.serial || !device.in || !device.out) return ESP_ERR_NO_MEM;
    gpio_config_t key = {.pin_bit_mask=1ULL<<BSP_BUTTON_AI_GPIO,.mode=GPIO_MODE_INPUT,
                         .pull_up_en=GPIO_PULLUP_ENABLE,.pull_down_en=GPIO_PULLDOWN_DISABLE,
                         .intr_type=GPIO_INTR_DISABLE};
    esp_err_t res = gpio_config(&key);
    if (res != ESP_OK) return res;
    for (unsigned m = 1; m <= 3; ++m) {
        res = esp_iris_rpc_register(SERVICE,m,admin_rpc,NULL);
        if (res != ESP_OK) return res;
    }
    res = app_voice_init();
    if (res != ESP_OK) {
        atomic_store(&device.reason,res);
        show(PIN_BLOCKED,"音频启动失败，请重启设备");
        return ESP_OK;
    }
    res = app_link_init();
    if (res != ESP_OK) {
        atomic_store(&device.reason,res);
        show(PIN_BLOCKED, "请在 Vibe Mode 中设置 Wi-Fi 后重启");
        return ESP_OK;
    }
    return xTaskCreate(run,"hermes_voice",16384,NULL,5,NULL) == pdPASS ? ESP_OK : ESP_ERR_NO_MEM;
}
