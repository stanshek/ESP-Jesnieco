// SPDX-License-Identifier: Apache-2.0
// Modified for the Jesnieco source distribution. See the repository NOTICE.
// Include the worker so the private coordinator and its real state are tested.
#include "assistant.c"

static int16_t mic[IN_SAMPLES], speaker[OUT_SAMPLES];
static uint8_t jpeg[] = {0xff, 0xd8, 0x21, 0xff, 0xd9};
typedef enum {
    SEND, CANCEL_PREVIEW, CANCEL_REVIEW, RETAKE, PREVIEW_TIMEOUT, REVIEW_TIMEOUT,
    EARLY_SHUTTER, EARLY_UPLOAD, DOUBLE_SHUTTER, LOCK_PREVIEW, LOCK_REVIEW, LOCK_BEFORE_SEND,
    CANCEL_FRAME, FRAME_FAILED, CLOSE_FAILED, DISPLAY_FAILED, OFFLINE, PAIR_CHANGED,
    RAPID_SHUTTER, RAPID_UPLOAD, OPEN_ONCE, OPEN_FAIL, LOCK_RETRY, CANCEL_RETRY, RENDER_FAILED,
    WARMUP_ONCE, WARMUP_TIMEOUT, WARMUP_CLEANUP, RESUMED
} scenario_t;

static struct {
    scenario_t scenario;
    int64_t ms, entered;
    bool held, lock, no_camera, lock_after_capture, lock_after_send, lock_in_audio;
    bool camera, cancelled, offline, approved;
    int opens, frames, published, shown, reviews;
    int64_t first_open;
    bool stalled_tap;
    int captures, releases, uploads, next, asks, plays;
    bool enroll, expire_in_audio, expire_after_send, silent, pair_at_mutex;
    int randoms, pauses, locks, forgets, unlocks, polls, resumes, approvals;
    char header[33], ticket[33];
    const char *reply;
    app_camera_stage_t stage;
    char message[96];
    esp_err_t result;
    app_link_turn_t turn;
} sim;

app_link_turn_t app_link_last_turn(void) { return sim.turn; }

int64_t esp_timer_get_time(void) { return sim.ms * 1000; }
void esp_fill_random(void *out, size_t n)
{
    assert(n == 16 && sim.held);
    for (size_t i = 0; i < n; ++i) ((uint8_t *)out)[i] = (uint8_t)(i * 17 + sim.randoms);
    ++sim.randoms;
}

void app_link_set_turn(const char *ticket)
{
    assert(sim.held);
    if (!ticket) {
        memset(sim.header, 0, sizeof(sim.header));
        return;
    }
    assert(!sim.header[0] && strlen(ticket) == 32 && strspn(ticket, "0123456789abcdef") == 32);
    strcpy(sim.header, ticket);
}

esp_err_t app_link_pause(void)
{
    assert(sim.held && device.view == PIN_BUSY && sim.header[0] && !strcmp(sim.header, sim.ticket));
    assert(!speaker[0] && !speaker[OUT_SAMPLES-1] && !mic[0] && !device.text[0]);
    ++sim.pauses;
    return ESP_OK;
}

esp_err_t app_link_lock(void)
{
    assert(sim.held && device.view == PIN_BUSY && !sim.header[0] && !device.turn[0]);
    ++sim.locks;
    return ESP_OK;
}

void app_link_forget(void)
{
    assert(sim.held && !sim.header[0]);
    ++sim.forgets;
}

esp_err_t app_link_pin_status(bool *enroll)
{
    assert(sim.held && !sim.header[0]);
    *enroll = sim.enroll;
    return ESP_OK;
}

bool app_hello_take_pin(app_hello_handle_t ui, char out[7])
{
    assert(ui == device.ui && !sim.held && device.view == (sim.enroll ? PIN_SET : PIN));
    memset(out, '0', 6);
    return true;
}

esp_err_t app_link_unlock(const char *pin, bool enroll)
{
    assert(sim.held && !sim.header[0] && strlen(pin) == 6 && enroll == sim.enroll);
    assert(!enroll || !device.turn[0]);
    return ESP_OK;
}

void app_hello_unlock(app_hello_handle_t ui)
{
    assert(ui == device.ui && !sim.held);
    ++sim.unlocks;
}

void vTaskDelay(int ticks)
{
    sim.ms += ticks;
    if (sim.opens && sim.scenario == LOCK_RETRY) sim.lock = true;
    if (sim.opens && sim.scenario == CANCEL_RETRY) sim.cancelled = true;
    assert(sim.ms <= 2 * PHOTO_TIMEOUT_MS + 500);
}
int gpio_get_level(int pin) { assert(pin == BSP_BUTTON_AI_GPIO); return 1; }
bool app_hello_take_lock(app_hello_handle_t ui) { (void)ui; return sim.lock; }
bool app_hello_camera_cancelled(app_hello_handle_t ui) { (void)ui; return sim.cancelled; }
esp_gsp_err_t app_hello_camera_error(app_hello_handle_t ui)
{
    (void)ui;
    return sim.scenario == RENDER_FAILED && sim.cancelled ? ESP_ERR_NO_MEM : ESP_OK;
}
bool app_link_online(void) { return !sim.offline; }

int xSemaphoreTake(SemaphoreHandle_t sem, int timeout)
{
    assert(sem == &sim && !sim.held && timeout == portMAX_DELAY);
    if (sim.scenario == LOCK_BEFORE_SEND) sim.lock = true;
    if (sim.pair_at_mutex) device.paired_now = true;
    sim.held = true;
    return pdTRUE;
}

void xSemaphoreGive(SemaphoreHandle_t sem)
{
    assert(sem == &sim && sim.held && !sim.header[0]);
    sim.held = false;
}

void app_hello_status(app_hello_handle_t ui, const char *view, const char *text)
{
    (void)ui;
    assert((!sim.lock || device.view == PIN_BUSY) && !strcmp(view, views[device.view]));
    sim.entered = sim.ms;
    if (device.view == ERROR_VIEW) {
        assert(text && strlen(text) < sizeof(sim.message));
        strcpy(sim.message, text);
    }
    if (device.view == PREVIEW) {
        assert((!sim.camera || sim.scenario == RESUMED) && sim.captures == sim.releases);
        sim.stalled_tap = false;
        sim.published = sim.shown = 0;
    } else if (device.view == REVIEW) {
        assert(!sim.camera && sim.captures == sim.releases + 1 && sim.shown == jpeg[2]);
        assert(!mic[0] && !mic[APP_CAMERA_PREVIEW_PIXELS - 1]);
        ++sim.reviews;
    }
    if (device.view == SPEAK || device.view == REPLY || device.view == MORE || device.view == APPROVE)
        assert(!strcmp(text, sim.reply + 1));
}

app_hello_camera_action_t app_hello_take_camera(app_hello_handle_t ui)
{
    (void)ui;
    if (device.view == PREVIEW) {
        if (sim.stalled_tap) return APP_HELLO_CAMERA_SHUTTER;
        if (sim.scenario == EARLY_SHUTTER) return APP_HELLO_CAMERA_SHUTTER;
        if (sim.scenario == RAPID_SHUTTER && sim.published) return APP_HELLO_CAMERA_SHUTTER;
        if (sim.ms - sim.entered < 400 || sim.scenario == PREVIEW_TIMEOUT) return APP_HELLO_CAMERA_IDLE;
        if (sim.scenario == CANCEL_PREVIEW) return APP_HELLO_CAMERA_CANCEL;
        if (sim.scenario == EARLY_UPLOAD) return APP_HELLO_CAMERA_UPLOAD;
        return APP_HELLO_CAMERA_SHUTTER;
    }
    assert(device.view == REVIEW && !sim.camera);
    if (sim.scenario == RAPID_UPLOAD) return APP_HELLO_CAMERA_UPLOAD;
    if (sim.ms - sim.entered < 400) return APP_HELLO_CAMERA_IDLE;
    switch (sim.scenario) {
    case CANCEL_REVIEW: return APP_HELLO_CAMERA_CANCEL;
    case DOUBLE_SHUTTER: return APP_HELLO_CAMERA_SHUTTER;
    case REVIEW_TIMEOUT: return APP_HELLO_CAMERA_IDLE;
    case LOCK_REVIEW: sim.lock = true; break;
    case OFFLINE: sim.offline = true; break;
    case PAIR_CHANGED: device.paired_now = true; break;
    case RETAKE: if (sim.reviews == 1) return APP_HELLO_CAMERA_RETAKE; break;
    default: break;
    }
    sim.approved = true;
    return APP_HELLO_CAMERA_UPLOAD;
}

app_camera_stage_t app_camera_last_stage(void) { return sim.stage; }

esp_err_t app_camera_preview_open(bool (*cancel)(void))
{
    assert(device.view == PREVIEW && !cancel() && !sim.camera);
    ++sim.opens;
    if (sim.opens == 1) sim.first_open = sim.ms;
    if (sim.scenario == WARMUP_CLEANUP) {
        sim.stage = APP_CAMERA_CLOSE;
        return ESP_ERR_TIMEOUT;
    }
    if (sim.scenario == WARMUP_TIMEOUT || (sim.scenario == WARMUP_ONCE && sim.opens == 1)) {
        sim.stage = APP_CAMERA_STREAM;
        return ESP_ERR_TIMEOUT;
    }
    if (sim.scenario == WARMUP_ONCE) assert(sim.opens == 2 && sim.ms - sim.first_open >= 500);
    if (sim.no_camera) return ESP_ERR_NOT_FOUND;
    if ((sim.scenario == OPEN_ONCE && sim.opens == 1) || sim.scenario == OPEN_FAIL ||
        sim.scenario == LOCK_RETRY || sim.scenario == CANCEL_RETRY) {
        sim.stage = APP_CAMERA_OPEN;
        return ESP_FAIL;
    }
    sim.camera = true;
    sim.entered = sim.ms;
    return ESP_OK;
}

esp_err_t app_camera_preview_next(uint16_t *data, size_t pixels, bool (*cancel)(void))
{
    assert(sim.camera && !cancel() && pixels == APP_CAMERA_PREVIEW_PIXELS);
    data[0] = data[pixels - 1] = (uint16_t)++sim.frames;
    if (sim.scenario == RESUMED && sim.frames == 3) {
        sim.ms += 1000;
        sim.stalled_tap = true;
    }
    sim.stage = sim.frames == 1 ? APP_CAMERA_FIRST_FRAME : APP_CAMERA_NEXT_FRAME;
    if (sim.scenario == LOCK_PREVIEW) sim.lock = true;
    if (sim.scenario == CANCEL_FRAME) sim.cancelled = true;
    if (cancel()) return ESP_ERR_INVALID_STATE;
    return sim.scenario == FRAME_FAILED ? ESP_FAIL : ESP_OK;
}

bool app_camera_preview_restarted(void) { return sim.scenario == RESUMED && sim.frames == 3; }

bool app_hello_camera_frame(app_hello_handle_t ui, const uint16_t *pixels)
{
    assert(!sim.stalled_tap);
    (void)ui;
    assert(sim.camera && !sim.lock && !sim.cancelled && device.view == PREVIEW);
    assert(pixels[0] == sim.frames && pixels[APP_CAMERA_PREVIEW_PIXELS - 1] == sim.frames);
    ++sim.published;
    if (sim.scenario == RENDER_FAILED) {
        sim.cancelled = true;
        return true; // Mailbox accepted the frame but GSP rejected the canvas.
    }
    sim.shown = pixels[0];
    return sim.scenario != DISPLAY_FAILED;
}

esp_err_t app_camera_preview_close(void)
{
    sim.camera = false;
    if (sim.scenario == CLOSE_FAILED) sim.stage = APP_CAMERA_CLOSE;
    return sim.scenario == CLOSE_FAILED ? ESP_FAIL : ESP_OK;
}

esp_err_t app_camera_preview_shutter(app_camera_photo_t *photo, bool (*cancel)(void))
{
    assert(device.view == PREVIEW && sim.camera && !cancel() && !photo->data && !photo->size);
    assert(sim.published > 1 && sim.shown == sim.frames && !sim.uploads);
    ++sim.captures;
    jpeg[2] = (uint8_t)sim.frames;
    *photo = (app_camera_photo_t){jpeg, sizeof(jpeg)};
    sim.camera = false;
    sim.lock = sim.lock_after_capture;
    return ESP_OK;
}

void app_camera_release(app_camera_photo_t *photo)
{
    if (!photo->data) return;
    assert(photo->data == jpeg && photo->size == sizeof(jpeg));
    jpeg[2] = 0;
    ++sim.releases;
    *photo = (app_camera_photo_t){0};
}

static esp_err_t respond(int16_t *out, size_t cap, size_t *samples, char *text, size_t size)
{
    assert(sim.held && out == speaker && cap == OUT_SAMPLES && size == sizeof(device.text));
    out[0] = out[cap - 1] = 123;
    text[size - 1] = 'x';
    size_t bytes = strlen(sim.reply) + 1;
    assert(bytes <= size);
    memcpy(text, sim.reply, bytes);
    *samples = sim.silent ? 0 : 1;
    sim.lock = sim.lock_after_send;
    if (sim.expire_after_send) device.last_use = sim.ms - IDLE_MS;
    return sim.result;
}

esp_err_t app_link_analyze(const uint8_t *data, size_t len, bool (*cancel)(void),
                          int16_t *out, size_t cap, size_t *n, char *text, size_t size)
{
    assert(!sim.header[0] && !device.turn[0]);
    assert(device.view == READING && data == jpeg && len == sizeof(jpeg) && !cancel());
    assert(sim.approved && !sim.camera && data[2] == sim.shown && sim.reviews == sim.captures);
    assert(sim.releases == sim.captures - 1 && !sim.uploads && !sim.offline);
    ++sim.uploads;
    return respond(out, cap, n, text, size);
}

esp_err_t app_link_action(const char *action, int16_t *out, size_t cap, size_t *n, char *text, size_t size)
{
    assert(device.view == THINK);
    if (!strcmp(action, "resume")) {
        assert(sim.unlocks && sim.header[0] && !strcmp(sim.header, sim.ticket));
        ++sim.resumes;
    } else {
        assert(!sim.header[0]);
        if (!strcmp(action, "poll")) ++sim.polls;
        else if (!strcmp(action, "next")) ++sim.next;
        else {
            assert((!strcmp(action, "allow") || !strcmp(action, "deny")) && !device.turn[0]);
            ++sim.approvals;
        }
    }
    return respond(out, cap, n, text, size);
}

esp_err_t app_link_ask(const int16_t *in, size_t len, int16_t *out, size_t cap,
                       size_t *n, char *text, size_t size)
{
    assert(in == mic && len == 4000 && mic[0] == 42 && device.view == THINK);
    assert(sim.header[0] && strcmp(sim.ticket, sim.header));
    strcpy(sim.ticket, sim.header);
    ++sim.asks;
    return respond(out, cap, n, text, size);
}

esp_err_t app_voice_play(const int16_t *pcm, size_t samples, bool (*cancel)(void))
{
    assert(!sim.held && device.view == SPEAK && pcm == speaker && samples == 1 && pcm[0] == 123);
    assert(!sim.camera && sim.releases == sim.captures);
    ++sim.plays;
    sim.lock = sim.lock_in_audio;
    if (sim.expire_in_audio) device.last_use = sim.ms - IDLE_MS;
    assert(cancel() == (sim.lock || sim.expire_in_audio));
    return ESP_OK;
}

static void reset(void)
{
    assert(!sim.held && !speaker[0] && !speaker[OUT_SAMPLES - 1]);
    assert(!device.text[0] && !device.text[sizeof(device.text) - 1]);
    assert(!sim.camera && sim.releases == sim.captures);
    assert(!mic[0] && !mic[APP_CAMERA_PREVIEW_PIXELS - 1]);
    memset(&sim, 0, sizeof(sim));
    sim.reply = "Mfirst";
    device.in = mic;
    device.out = speaker;
    device.serial = &sim;
    device.view = READY;
    device.played = 0;
    device.reason = ESP_OK;
    device.camera_fault = NULL;
    device.camera_http = 0;
    device.last_use = 0;
    device.paired_now = false;
    device.must_lock = device.vision_more = false;
    discard_turn();
}

static void abandoned(scenario_t scenario, int captures, bool locked)
{
    reset();
    sim.scenario = scenario;
    assert(read_photo() == ESP_OK && !sim.uploads && !sim.asks && !sim.plays);
    assert(sim.captures == captures && sim.opens == 1 && device.must_lock == locked);
    assert(!device.last_use);
    if (!locked) assert(device.view == READY || device.view == ERROR_VIEW);
    if (scenario == PREVIEW_TIMEOUT || scenario == REVIEW_TIMEOUT) assert(sim.ms >= PHOTO_TIMEOUT_MS);
}

void app_hello_usage_result(app_hello_handle_t ui, uint32_t ticket,
                            app_hello_usage_state_t state, const app_usage_t *data)
{
    assert(ui == device.ui && ticket == 7 && (state == APP_HELLO_LOADED) == (data != NULL));
}

void app_hello_team_result(app_hello_handle_t ui, uint32_t ticket,
                           app_hello_usage_state_t state, const app_team_t *data)
{
    assert(ui == device.ui && ticket == 9 && (state == APP_HELLO_LOADED) == (data != NULL));
}

static void check_poll_health(void)
{
    reset();
    uint8_t buf[384];
    size_t len;
    device.poll_started_ms = 5;
    sim.ms = 100;
    usage_done(7, APP_LINK_ERR_TRANSPORT, NULL);
    sim.ms = 8040;
    team_done(9, APP_LINK_ERR_PENDING, NULL);
    assert(health_reply(buf, sizeof(buf), &len) == ESP_OK);
    assert(strstr((char *)buf, "\"usage_ok\":0,\"team_ok\":0"));
    char expected[96];
    snprintf(expected, sizeof(expected), "\"usage_err\":%d,\"team_err\":%d,\"usage_ms\":95,\"team_ms\":8035",
             APP_LINK_ERR_TRANSPORT, APP_LINK_ERR_PENDING);
    assert(strstr((char *)buf, expected));
    usage_done(7, ESP_OK, &(app_usage_t){0});
    team_done(9, ESP_OK, &(app_team_t){0});
    team_done(9, ESP_OK, &(app_team_t){0});
    assert(health_reply(buf, sizeof(buf), &len) == ESP_OK);
    assert(strstr((char *)buf, "\"usage_ok\":1,\"team_ok\":2"));
    assert(strstr((char *)buf, "\"usage_err\":0,\"team_err\":0"));
    assert(health_reply(buf, 100, &len) == ESP_ERR_INVALID_SIZE);
    assert(!device.last_use && !device.reason && !sim.plays && !sim.asks);
    device.view = PIN;
    assert(health_reply(buf, sizeof(buf), &len) == ESP_OK);
    assert(!strstr((char *)buf, "usage_ok") && !strstr((char *)buf, "team_ok"));
    assert(!strstr((char *)buf, "usage_err") && !strstr((char *)buf, "team_ms") &&
           !strstr((char *)buf, "poll_"));
}

static esp_err_t send_voice(const char *reply)
{
    mic[0] = mic[IN_SAMPLES-1] = 42;
    sim.reply = reply;
    esp_err_t result = exchange(NULL, 4000);
    assert(!sim.header[0] && !mic[0] && !mic[IN_SAMPLES-1] && sim.asks == sim.randoms);
    return result;
}

static void waiting(void)
{
    reset();
    assert(send_voice("W") == ESP_OK && device.view == THINK && !sim.plays);
    assert(!strcmp(device.turn, "00112233445566778899aabbccddeeff"));
    assert(!device.resuming && !device.deferred_samples && !device.must_lock);
}

static void expire_and_pause(void)
{
    device.last_use = sim.ms - IDLE_MS;
    int pauses = sim.pauses;
    assert(should_lock());
    lock_now();
    assert(!device.must_lock && device.view == PIN_BUSY && sim.pauses == pauses + 1);
    assert(!strcmp(device.turn, sim.ticket) && !device.resuming && !device.deferred_samples);
    assert(!sim.header[0] && !sim.locks && !sim.forgets);
}

static void recover(const char *reply)
{
    assert(unlock() && device.last_use == sim.ms);
    int64_t login = device.last_use;
    sim.ms += 200;
    sim.reply = reply;
    int resumes = sim.resumes;
    assert(resume_turn() > sim.ms);
    assert(sim.resumes == resumes + 1 && sim.asks == 1 && sim.randoms == 1 && !sim.header[0]);
    assert(device.last_use == login && !sim.approvals);
}

static void check_turn_recovery(void)
{
    // Repeated W and local playback cannot replay an ask or renew the PIN.
    waiting();
    assert(exchange("poll", 0) == ESP_OK && sim.polls == 1);
    expire_and_pause();
    recover("W");
    assert(device.view == THINK && device.resuming && !sim.plays);
    sim.reply = "Mfirst";
    assert(exchange("poll", 0) == ESP_OK && device.view == MORE && device.deferred_samples == 1);
    assert(sim.polls == 2 && !sim.plays && speaker[0] && !strcmp(device.text, sim.reply));
    int64_t login = device.last_use;
    play_deferred();
    assert(sim.plays == 1 && !sim.next && device.view == MORE && device.last_use == login);
    assert(!device.turn[0] && !device.deferred_samples && !device.text[0] && !speaker[0]);
    play_deferred();
    assert(sim.plays == 1 && !sim.next);
    sim.reply = "Rlast";
    assert(exchange("next", 0) == ESP_OK && sim.next == 1 && sim.plays == 2 && device.view == REPLY);
    lock_now();
    assert(sim.locks == 1 && sim.pauses == 1);

    // A first segment interrupted during speech, and again while waiting
    // for an explicit Continue, remains recoverable without audio on unlock.
    reset();
    sim.expire_in_audio = true;
    assert(send_voice("Ranswer") == ESP_OK && device.must_lock && sim.plays == 1 && !device.played);
    expire_and_pause();
    sim.expire_in_audio = false;
    recover("Ranswer");
    assert(device.deferred_samples && sim.plays == 1);
    expire_and_pause();
    recover("Ranswer");
    assert(device.deferred_samples && sim.plays == 1 && sim.asks == 1);
    play_deferred();
    assert(device.view == REPLY && !device.turn[0] && device.played == 1 && sim.plays == 2);

    waiting();
    sim.expire_after_send = true;
    sim.reply = "Ranswer";
    assert(exchange("poll", 0) == ESP_OK && device.must_lock && !sim.plays && device.turn[0]);
    expire_and_pause();
    sim.expire_after_send = false;
    sim.silent = true;
    recover("Rtext");
    assert(!sim.plays && !device.deferred_samples && !device.turn[0] && device.view == REPLY);

    // A failed poll, or loss of Wi-Fi before polling, must not erase the ticket.
    waiting();
    sim.result = ESP_ERR_TIMEOUT;
    assert(exchange("poll", 0) == ESP_ERR_TIMEOUT && device.must_lock && device.turn[0]);
    lock_now();
    assert(sim.pauses == 1);
    sim.result = ESP_OK;
    recover("W");
    sim.offline = true;
    assert(should_lock());
    lock_now();
    assert(sim.forgets == 1 && sim.pauses == 1 && !sim.locks && device.turn[0]);
    sim.offline = false;
    recover("Rdone");
    assert(!sim.plays && device.deferred_samples);
    sim.lock = true;
    play_deferred();
    assert(!sim.plays && device.must_lock && !device.turn[0] && !speaker[0]);
    lock_now();
    assert(sim.locks == 1);

    reset();
    sim.result = APP_LINK_ERR_TRANSPORT;
    sim.turn.stage = APP_LINK_WAIT;
    assert(send_voice("W") == APP_LINK_ERR_TRANSPORT && device.must_lock && device.turn[0]);
    lock_now();
    assert(sim.pauses == 1);
    reset();
    sim.result = APP_LINK_ERR_SILENT;
    assert(send_voice("W") == APP_LINK_ERR_SILENT && !device.must_lock && !device.turn[0]);

    // Obsolete services or missing turns leave the new PIN session usable.
    const esp_err_t missing[] = {APP_LINK_ERR_NO_TURN, APP_LINK_ERR_LEGACY, APP_LINK_ERR_SERVER};
    for (size_t i = 0; i < sizeof(missing) / sizeof(*missing); ++i) {
        waiting();
        expire_and_pause();
        sim.result = missing[i];
        recover("W");
        assert(device.view == ERROR_VIEW && sim.message[0] && !device.must_lock && !device.turn[0]);
        assert(!sim.plays && !sim.locks && !device.resuming);
    }
    waiting();
    expire_and_pause();
    sim.result = APP_LINK_ERR_UNAUTHORIZED;
    recover("W");
    assert(device.must_lock && !device.turn[0]);
    lock_now();
    assert(sim.locks == 1);
}

static void check_turn_isolation(void)
{
    // Manual lock and pairing have priority even when another reason has
    // already set must_lock, including a change while waiting on the mutex.
    waiting();
    device.last_use = -IDLE_MS;
    assert(should_lock());
    sim.lock = true;
    lock_now();
    assert(sim.locks == 1 && !sim.pauses && !device.turn[0]);
    waiting();
    sim.pair_at_mutex = true;
    lock_now();
    assert(sim.locks == 1 && !sim.pauses && !device.turn[0]);
    waiting();
    expire_and_pause();
    assert(unlock());
    sim.pair_at_mutex = true;
    (void)resume_turn();
    assert(device.must_lock && !device.turn[0] && !sim.resumes && !sim.plays);
    waiting();
    expire_and_pause();
    sim.enroll = true;
    assert(unlock() && device.view == READY && !device.turn[0] && !sim.resumes);

    waiting();
    sim.reply = "Apermission";
    assert(exchange("poll", 0) == ESP_OK && device.view == APPROVE && !device.turn[0]);
    sim.reply = "W";
    assert(exchange("deny", 0) == ESP_OK && sim.approvals == 1 && !device.turn[0]);
    lock_now();
    assert(!sim.pauses && sim.locks == 1);
    waiting();
    sim.expire_after_send = true;
    sim.reply = "Apermission";
    assert(exchange("poll", 0) == ESP_OK && device.must_lock && !device.turn[0]);
    lock_now();
    assert(!sim.pauses && sim.locks == 1 && !sim.approvals);

    waiting();
    expire_and_pause();
    recover("Rhidden");
    assert(send_voice("Rnew") == ESP_OK && sim.asks == 2 && sim.randoms == 2);
    assert(!device.deferred_samples && sim.plays == 1 && !device.turn[0]);
    waiting();
    sim.reply = "Mphoto";
    assert(read_photo() == ESP_OK && !device.turn[0] && device.vision_more && sim.uploads == 1);
    assert(exchange("next", 0) == ESP_OK && !device.turn[0] && sim.next == 1);
    lock_now();
    assert(!sim.pauses && sim.locks == 1 && !device.vision_more);
}

int main(void)
{
    check_turn_recovery();
    check_turn_isolation();
    check_poll_health();
    reset();
    sim.lock = true;
    assert(read_photo() == ESP_OK && device.must_lock && !sim.opens);
    reset();
    sim.ms = IDLE_MS;
    assert(read_photo() == ESP_OK && device.must_lock && !sim.opens);
    abandoned(LOCK_PREVIEW, 0, true);
    abandoned(LOCK_REVIEW, 1, true);
    abandoned(LOCK_BEFORE_SEND, 1, true);
    abandoned(PAIR_CHANGED, 1, true);
    abandoned(CANCEL_PREVIEW, 0, false);
    abandoned(CANCEL_FRAME, 0, false);
    abandoned(CANCEL_REVIEW, 1, false);
    abandoned(PREVIEW_TIMEOUT, 0, false);
    abandoned(REVIEW_TIMEOUT, 1, false);
    abandoned(EARLY_SHUTTER, 0, false);
    abandoned(EARLY_UPLOAD, 0, false);
    abandoned(RAPID_SHUTTER, 0, false);
    abandoned(RAPID_UPLOAD, 1, false);
    abandoned(DOUBLE_SHUTTER, 1, false);
    abandoned(FRAME_FAILED, 0, false);
    assert(strstr(sim.message, "相机首帧失败 (") && device.reason == ESP_FAIL);
    abandoned(DISPLAY_FAILED, 0, false);
    assert(strstr(sim.message, "显示取景画面失败 (") && device.reason == ESP_ERR_INVALID_STATE);
    abandoned(RENDER_FAILED, 0, false);
    assert(strstr(sim.message, "显示取景画面内存不足 (") && device.reason == ESP_ERR_NO_MEM);
    abandoned(CLOSE_FAILED, 1, false);
    assert(strstr(sim.message, "关闭相机失败 (") && device.reason == ESP_FAIL);
    abandoned(LOCK_RETRY, 0, true);
    abandoned(CANCEL_RETRY, 0, false);
    abandoned(WARMUP_CLEANUP, 0, false);
    assert(strstr(sim.message, "关闭相机超时 ("));
    reset();
    sim.scenario = WARMUP_ONCE;
    assert(read_photo() == ESP_OK && sim.opens == 2 && sim.captures == 1 && sim.uploads == 1);
    reset();
    sim.scenario = WARMUP_TIMEOUT;
    assert(read_photo() == ESP_OK && sim.opens == 2 && !sim.captures && !sim.uploads);
    assert(sim.ms - sim.first_open == 500 && strstr(sim.message, "启动取景超时 ("));
    reset();
    sim.scenario = RESUMED;
    assert(read_photo() == ESP_OK && sim.opens == 1 && sim.frames > 4 && sim.uploads == 1);
    reset();
    sim.scenario = OPEN_FAIL;
    assert(read_photo() == ESP_OK && sim.opens == 2 && !sim.captures && !sim.uploads);
    assert(strstr(sim.message, "打开相机失败 (") && device.reason == ESP_FAIL);
    reset();
    sim.scenario = OPEN_ONCE;
    assert(read_photo() == ESP_OK && sim.opens == 2 && sim.captures == 1 && sim.uploads == 1);
    abandoned(OFFLINE, 1, false);
    // The PIN can expire partway through either local stage.
    reset();
    device.last_use = 100 - IDLE_MS;
    device.probe = true;
    assert(read_photo() == ESP_OK && device.must_lock && !sim.opens && !sim.captures && !device.probe);
    reset();
    device.last_use = 650 - IDLE_MS;
    assert(read_photo() == ESP_OK && device.must_lock && sim.reviews == 1 && !sim.uploads);
    reset();
    sim.no_camera = true;
    assert(read_photo() == ESP_OK && device.view == ERROR_VIEW && !sim.uploads);
    assert(sim.opens == 1 && strstr(sim.message, "关机检查左槽"));
    sim.stage = APP_CAMERA_FIRST_FRAME;
    show_camera_error(ESP_ERR_INVALID_SIZE, false);
    assert(strstr(sim.message, "相机首帧不完整 (") && device.reason == ESP_ERR_INVALID_SIZE);
    sim.stage = APP_CAMERA_STREAM;
    show_camera_error(ESP_ERR_TIMEOUT, false);
    assert(strstr(sim.message, "启动取景超时 (") && device.reason == ESP_ERR_TIMEOUT);
    assert(strstr(sim.message, "断电关机 10 秒"));
    uint8_t status[384];
    size_t length = 0;
    show(READY, NULL);
    assert(health_reply(status, sizeof(status), &length) == ESP_OK);
    assert(length == strlen((char *)status) && strstr((char *)status, "\"cam\":\"启动取景\""));
    assert(health_reply(status, 10, &length) == ESP_ERR_INVALID_SIZE);
    reset();
    sim.turn = (app_link_turn_t){APP_LINK_STATUS, 400};
    show_analysis_error(APP_LINK_ERR_SERVER, false);
    assert(!strcmp(sim.message, "照片请求被拒\nHTTP 400"));
    show(READY, NULL);
    assert(health_reply(status, sizeof(status), &length) == ESP_OK);
    assert(strstr((char *)status, "\"http\":400") && strstr((char *)status, "\"cam\":\"分析服务\""));
    sim.turn.http = 503;
    show_analysis_error(APP_LINK_ERR_SERVER, false);
    assert(strstr(sim.message, "服务不可用") && strstr(sim.message, "HTTP 503"));
    sim.turn.http = 404;
    show_analysis_error(APP_LINK_ERR_LEGACY, false);
    assert(strstr(sim.message, "请更新 Bridge 图像服务"));
    sim.turn.http = 429;
    show_analysis_error(APP_LINK_ERR_RATE_LIMIT, false);
    assert(strstr(sim.message, "当前对话"));
    sim.turn = (app_link_turn_t){APP_LINK_SEND, 0};
    show_analysis_error(APP_LINK_ERR_TRANSPORT, false);
    assert(strstr(sim.message, "上传照片") && !strstr(sim.message, "HTTP") && !device.camera_http);
    sim.turn.stage = APP_LINK_WAIT;
    show_analysis_error(ESP_ERR_TIMEOUT, false);
    assert(strstr(sim.message, "等待分析超时\n错误码 "));
    show_analysis_error(ESP_ERR_TIMEOUT, true);
    assert(strstr(sim.message, "等待续读超时"));
    sim.turn = (app_link_turn_t){APP_LINK_RECEIVE, 200};
    show_analysis_error(ESP_ERR_INVALID_RESPONSE, false);
    assert(strstr(sim.message, "接收结果") && !strstr(sim.message, "HTTP 200"));
    assert(health_reply(status, sizeof(status), &length) == ESP_OK && strstr((char *)status, "\"http\":200"));
    sim.turn = (app_link_turn_t){APP_LINK_SEND, 0};
    show_analysis_error(APP_LINK_ERR_OFFLINE, false);
    assert(strstr(sim.message, "网络断开") && keep_camera_error(device.view, sim.ms + 8000));
    assert(!keep_camera_error(PIN, sim.ms + 8000) && !keep_camera_error(ERROR_VIEW, sim.ms));
    reset_diagnostics();
    assert(!device.camera_fault && !device.camera_http && !device.reason && !keep_camera_error(ERROR_VIEW, sim.ms + 1));
    assert(!sim.uploads && !sim.plays);
    reset();
    assert(health_reply(status, sizeof(status), &length) == ESP_OK);
    assert(strstr((char *)status, "\"cam\":\"\""));
    assert(strstr((char *)status, "\"http\":0"));
    sim.lock_after_capture = true;
    assert(read_photo() == ESP_OK && device.must_lock && !sim.uploads && sim.releases == 1);
    reset();
    sim.result = APP_LINK_ERR_TRANSPORT;
    assert(read_photo() == sim.result && sim.uploads == 1 && sim.releases == 1 && !sim.plays);
    reset();
    sim.lock_after_send = true;
    assert(read_photo() == ESP_OK && device.must_lock && !sim.plays && sim.releases == 1);
    reset();
    sim.lock_in_audio = true;
    assert(read_photo() == ESP_OK && device.must_lock && !device.vision_more && !device.played);
    reset();
    sim.scenario = RETAKE;
    assert(read_photo() == ESP_OK && sim.opens == 2 && sim.frames >= 4 && sim.reviews == 2);
    assert(sim.uploads == 1 && sim.releases == 2 && sim.plays == 1);

    // Every visual continuation is still read-only, even after a second M.
    const char *bad[] = {"Aapprove", "Wpoll", "Qask", "?unknown", "R", "M"};
    for (size_t i = 0; i < sizeof(bad) / sizeof(*bad); ++i) {
        reset();
        sim.reply = bad[i];
        assert(read_photo() == ESP_ERR_INVALID_RESPONSE && !sim.plays && sim.releases == 1);
        reset();
        assert(read_photo() == ESP_OK && device.vision_more && device.view == MORE);
        assert(exchange("next", 0) == ESP_OK && device.vision_more);
        sim.reply = bad[i];
        assert(exchange("next", 0) == ESP_ERR_INVALID_RESPONSE && !device.vision_more);
        assert(sim.plays == 2 && sim.next == 2 && sim.uploads == 1 && !sim.asks && device.view != APPROVE);
    }
    reset();
    assert(read_photo() == ESP_OK);
    sim.reply = "RApprove this action";
    assert(exchange("next", 0) == ESP_OK && device.view == REPLY && !device.vision_more);
    assert(sim.plays == 2 && sim.next == 1 && sim.captures == 1 && sim.releases == 1);
    reset();
    assert(read_photo() == ESP_OK && device.vision_more);
    sim.lock_after_send = true;
    assert(exchange("next", 0) == ESP_OK && device.must_lock && !device.vision_more);
    assert(sim.plays == 1 && sim.next == 1 && sim.uploads == 1);

    // New voice input replaces the photo context and may still ask for approval.
    reset();
    assert(read_photo() == ESP_OK && device.vision_more);
    mic[0] = mic[IN_SAMPLES - 1] = 42;
    sim.reply = "Areview";
    assert(exchange(NULL, 4000) == ESP_OK && device.view == APPROVE && !device.vision_more);
    assert(sim.asks == 1 && sim.plays == 1 && !mic[0] && !mic[IN_SAMPLES - 1]);
    reset();
    puts("Voice recovery and photo coordinator checks passed (mock PIN, camera, link and speech)");
    return 0;
}
