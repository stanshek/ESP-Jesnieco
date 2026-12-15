// SPDX-License-Identifier: Apache-2.0
// Modified for the Jesnieco source distribution. See the repository NOTICE.
#include "app_link.h"
#include "station.h"
#include "ima_voice.h"
#include "esp_heap_caps.h"
#include "esp_wifi.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "freertos/idf_additions.h"
#include "freertos/queue.h"

#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "esp_crt_bundle.h"
#include "esp_http_client.h"
#include "esp_log.h"
#include "esp_timer.h"
#include "mbedtls/platform_util.h"
#include "nvs.h"
#include "sdkconfig.h"

#if !CONFIG_MBEDTLS_CERTIFICATE_BUNDLE || !CONFIG_MBEDTLS_HAVE_TIME_DATE || !CONFIG_ESP_HTTP_CLIENT_ENABLE_HTTPS
#error "app_link needs HTTPS, certificate bundle and certificate expiry validation"
#endif
#if __BYTE_ORDER__ != __ORDER_LITTLE_ENDIAN__
#error "The Jesnieco PCM wire format assumes a little-endian target"
#endif

static const char HEX_LOWER[] = "0123456789abcdef";
static const char HEX_ANY_CASE[] = "0123456789ABCDEFabcdef";

enum {
    TOKEN_CHARS = 64,
    TURN_CHARS = 32,
    PIN_DIGITS = 6,
    HOST_CHARS = 253,
    PORT_SUFFIX = 6, /* Colon and 5 decimal digits. */
    MAX_TEXT = 1024,
    MAX_AUDIO_SAMPLES = 25 * 16000,
    MAX_JPEG_BYTES = 256 * 1024,
    IO_CHUNK = 4096,
    CONNECT_MS = 12000,
    CHECK_MS = 20000,
    POLL_MS = 20000,
    POLL_READ_TRIES = 3,
    VOICE_MS = 120000,
    BODY_IDLE_MS = 12000,
};

typedef enum {
    OP_CHECK, OP_UNLOCK, OP_ENROLL, OP_VOICE, OP_ACTION, OP_LOCK, OP_USAGE, OP_VISION, OP_ANALYZE,
    OP_TEAM, OP_BRIEF, OP_PAUSE, OP_RESUME,
} operation_t;

static const char turn_header[] = "X-Jesnieco-Turn";
static const char *const paths[] = {
    [OP_CHECK] = "/check", [OP_UNLOCK] = "/unlock", [OP_ENROLL] = "/enroll",
    [OP_VOICE] = "/voice", [OP_ACTION] = "/action", [OP_LOCK] = "/lock",
    [OP_USAGE] = "/usage", [OP_VISION] = "/vision", [OP_ANALYZE] = "/analyze",
    [OP_TEAM] = "/center", [OP_BRIEF] = "/brief",
    [OP_PAUSE] = "/pause", [OP_RESUME] = "/action",
};

static bool image_operation(operation_t op)
{
    return op == OP_VISION || op == OP_ANALYZE;
}

static bool poll_operation(operation_t op)
{
    return op == OP_USAGE || op == OP_TEAM;
}

/* Owned by the single serialized voice worker. Never persist a session. */
static struct {
    char token[TOKEN_CHARS + 1];
    char host[HOST_CHARS + PORT_SUFFIX + 1];
    char turn[TURN_CHARS + 1];
} session;

/* Background polls always have voice == NULL. Only the foreground
 * worker reads or updates this value. Reset even when local validation fails. */
static app_link_turn_t last_turn;

app_link_turn_t app_link_last_turn(void)
{
    return last_turn;
}

void app_link_forget(void)
{
    mbedtls_platform_zeroize(&session, sizeof(session));
}

void app_link_set_turn(const char *turn)
{
    mbedtls_platform_zeroize(session.turn, sizeof(session.turn));
    if (turn && strlen(turn) == TURN_CHARS && strspn(turn, HEX_LOWER) == TURN_CHARS) {
        memcpy(session.turn, turn, TURN_CHARS);
    }
}

typedef struct {
    union {
        app_usage_t usage;
        app_team_t team;
    };
    uint8_t frame[APP_TEAM_BYTES];
} poll_snapshot_t;

typedef struct {
    char host[HOST_CHARS + PORT_SUFFIX + 1];
    char auth[sizeof("Bearer ") + TOKEN_CHARS];
    char url[sizeof("https:///analyze") + HOST_CHARS + PORT_SUFFIX];
    char pair[TOKEN_CHARS + 1 + HOST_CHARS + 1];
    char new_token[TOKEN_CHARS + 1];
    char turn[TURN_CHARS + 1];
    bool needs_setup;
    esp_http_client_config_t config;
    esp_http_client_handle_t client;
    int64_t deadline_us;
    poll_snapshot_t *snapshot;
    uint64_t ack_id;
    bool (*cancel)(void);
} request_t;

typedef struct {
    uint8_t *packed;
    const uint8_t *jpeg;
    bool (*cancel)(void);
    size_t bytes;
    int16_t *output;
    size_t capacity;
    char *text;
    size_t text_capacity;
    size_t received;
} voice_t;

static bool digit(char c)
{
    return c >= '0' && c <= '9';
}

/* Accept only a DNS host and optional port, never a URL, path or userinfo. */
static bool valid_host(const char *s)
{
    size_t label = 0;
    const char *p = s;
    for (; *p && *p != ':'; ++p) {
        if (*p == '.') {
            if (label == 0 || p[-1] == '-') return false;
            label = 0;
            continue;
        }
        if (*p == '-') {
            if (!label) return false;
        } else if (!digit(*p) && !(*p >= 'a' && *p <= 'z') && !(*p >= 'A' && *p <= 'Z')) {
            return false;
        }
        if (++label > 63) return false;
    }
    if (label == 0 || p[-1] == '-' || p - s > HOST_CHARS) return false;
    if (!*p) return true;
    ++p;
    if (!*p || strlen(p) > 5) return false;
    unsigned port = 0;
    for (; *p; ++p) {
        if (!digit(*p)) return false;
        port = port * 10 + (unsigned)(*p - '0');
    }
    return port > 0 && port <= UINT16_MAX;
}

static esp_err_t load_pair(request_t *req, operation_t op)
{
    nvs_handle_t handle;
    esp_err_t err = nvs_open("jesniecov1", NVS_READONLY, &handle);
    if (err == ESP_ERR_NVS_NOT_FOUND) return APP_LINK_ERR_UNCONFIGURED;
    if (err != ESP_OK) return err;

    char *pair = req->pair;
    size_t n = sizeof(req->pair);
    err = nvs_get_blob(handle, "pair", pair, &n);
    nvs_close(handle);
    char *token = req->auth + sizeof("Bearer ") - 1;
    if (err == ESP_OK && n >= TOKEN_CHARS + 10 && n <= sizeof(req->pair) &&
        pair[n-1] == 0 && pair[TOKEN_CHARS] == 0 &&
        !memcmp(pair + n - 8, ".ts.net", 7) &&
        strlen(pair + TOKEN_CHARS + 1) == n - TOKEN_CHARS - 2) {
        memcpy(req->auth, "Bearer ", sizeof("Bearer ") - 1);
        memcpy(token, pair, TOKEN_CHARS + 1);
        memcpy(req->host, pair + TOKEN_CHARS + 1, n - TOKEN_CHARS - 1);
    } else {
        err = APP_LINK_ERR_UNCONFIGURED;
    }
    mbedtls_platform_zeroize(pair, sizeof(req->pair));
    if (err != ESP_OK) return err;
    if (!valid_host(req->host) || strlen(token) != TOKEN_CHARS ||
        strspn(token, HEX_ANY_CASE) != TOKEN_CHARS) return APP_LINK_ERR_UNCONFIGURED;
    if (op != OP_CHECK && op != OP_UNLOCK && op != OP_ENROLL) {
        if (!session.token[0] || strcmp(req->host, session.host) != 0) {
            return APP_LINK_ERR_UNAUTHORIZED;
        }
        memcpy(token, session.token, sizeof(session.token));
    }
    int len = snprintf(req->url, sizeof(req->url), "https://%s%s", req->host, paths[op]);
    if (len < 0 || (size_t)len >= sizeof(req->url)) return APP_LINK_ERR_UNCONFIGURED;
    return ESP_OK;
}

static esp_err_t set_budget(request_t *req, int max_ms)
{
    if (req->cancel && req->cancel()) return ESP_ERR_INVALID_STATE;
    if (!app_link_online()) return APP_LINK_ERR_OFFLINE;
    int64_t ms = (req->deadline_us - esp_timer_get_time()) / 1000;
    if (ms <= 0) return ESP_ERR_TIMEOUT;
    return esp_http_client_set_timeout_ms(req->client, ms < max_ms ? (int)ms : max_ms);
}

static esp_err_t io_failed(request_t *req, int64_t ret)
{
    if (!app_link_online()) return APP_LINK_ERR_OFFLINE;
    if (ret == -ESP_ERR_HTTP_EAGAIN || ret == ESP_ERR_HTTP_EAGAIN ||
        ret == ESP_ERR_TIMEOUT || esp_timer_get_time() >= req->deadline_us) return ESP_ERR_TIMEOUT;
    return APP_LINK_ERR_TRANSPORT;
}

static esp_err_t send_request(request_t *req, const voice_t *voice, const char *body)
{
    size_t bytes = body ? strlen(body) : (voice ? voice->bytes : 0);
    const char *src = body ? body : (voice ? (const char *)voice->packed : NULL);
    const char *type = voice && !body ? "audio/x-ima-adpcm" : "application/octet-stream";
    if (req->ack_id) {
        /* Binary little-endian ID, including embedded zeros. No ticket or action verb. */
        src = (const char *)&req->ack_id;
        bytes = sizeof(req->ack_id);
    } else if (voice && voice->jpeg) {
        src = (const char *)voice->jpeg;
        type = "image/jpeg";
    }
    esp_err_t err = esp_http_client_set_header(req->client, "Content-Type", type);
    if (err != ESP_OK) return err;
    err = esp_http_client_set_header(req->client, "Authorization", req->auth);
    if (err != ESP_OK) return err;
    if (req->turn[0]) {
        err = esp_http_client_set_header(req->client, turn_header, req->turn);
        if (err != ESP_OK) return err;
    }
    if (req->cancel && req->cancel()) return ESP_ERR_INVALID_STATE;
    if (voice) last_turn.stage = APP_LINK_CONNECT;
    err = esp_http_client_open(req->client, (int)bytes);
    if (err != ESP_OK) return io_failed(req, err);
    if (voice) last_turn.stage = APP_LINK_SEND;
    for (size_t offset = 0; offset < bytes;) {
        err = set_budget(req, BODY_IDLE_MS);
        if (err != ESP_OK) return err;
        size_t chunk = bytes - offset;
        if (chunk > IO_CHUNK) chunk = IO_CHUNK;
        int written = esp_http_client_write(req->client, src + offset, (int)chunk);
        if (written <= 0) return io_failed(req, written);
        offset += (size_t)written;
    }
    return ESP_OK;
}

static esp_err_t read_part(request_t *req, void *dst, size_t size, size_t *received)
{
    int n;
    unsigned tries = req->snapshot ? POLL_READ_TRIES : 1;
    do {
        esp_err_t err = set_budget(req, BODY_IDLE_MS);
        if (err != ESP_OK) return err;
        n = esp_http_client_read(req->client, dst, (int)(size > IO_CHUNK ? IO_CHUNK : size));
    } while (n == -ESP_ERR_HTTP_EAGAIN && --tries);
    if (n < 0) return io_failed(req, n);
    if (!n && !esp_http_client_is_complete_data_received(req->client)) {
        return APP_LINK_ERR_TRANSPORT;
    }
    *received = (size_t)n;
    return ESP_OK;
}

static esp_err_t read_exact(request_t *req, void *dst, size_t size)
{
    for (size_t offset = 0; offset < size;) {
        size_t n = 0;
        esp_err_t err = read_part(req, (uint8_t *)dst + offset, size - offset, &n);
        if (err != ESP_OK) return err;
        if (!n) return ESP_ERR_INVALID_RESPONSE;
        offset += n;
    }
    return ESP_OK;
}

/* The IDF parser may already have consumed a whole TCP segment while there
 * are unread body bytes in its cache. Probe EOF even after the final sample. */
static esp_err_t expect_eof(request_t *req)
{
    char extra;
    size_t n = 0;
    esp_err_t err = read_part(req, &extra, 1, &n);
    if (err != ESP_OK) return err;
    return n == 0 ? ESP_OK : ESP_ERR_INVALID_SIZE;
}

static bool valid_text(const char *text, size_t size)
{
    const unsigned char *p = (const unsigned char *)text;
    const unsigned char *end = p + size;
    while (p < end) {
        unsigned c = *p++;
        if (!c) return false;
        if (c < 0x80) continue;
        if (c < 0xc2 || c > 0xf4) return false;
        int more = c < 0xe0 ? 1 : (c < 0xf0 ? 2 : 3);
        if (end - p < more) return false;
        if ((c == 0xe0 && *p < 0xa0) || (c == 0xed && *p >= 0xa0) ||
            (c == 0xf0 && *p < 0x90) || (c == 0xf4 && *p >= 0x90)) return false;
        while (more-- > 0) {
            if ((*p++ & 0xc0) != 0x80) return false;
        }
    }
    return true;
}

static esp_err_t read_voice(request_t *req, operation_t op, voice_t *voice, int64_t length)
{
    uint32_t count = 0;
    esp_err_t err = read_exact(req, &count, sizeof(count));
    if (err != ESP_OK) return err;
    if (count > MAX_TEXT || count >= voice->text_capacity) return ESP_ERR_INVALID_SIZE;
    const size_t capacity = voice->capacity / 2;
    const int64_t prefix = (int64_t)sizeof(count) + count;
    if (length && length < prefix) return ESP_ERR_INVALID_RESPONSE;
    if (length > prefix + (int64_t)capacity) return ESP_ERR_INVALID_SIZE;
    err = read_exact(req, voice->text, count);
    if (err != ESP_OK) return err;
    if (!valid_text(voice->text, count)) return ESP_ERR_INVALID_RESPONSE;
    voice->text[count] = '\0';
    /* Only a native conversation may open an approval or enter the polling loop. */
    if ((op == OP_RESUME && (!count || !strchr("WARMQ", voice->text[0]))) ||
        (op == OP_BRIEF && (count < 2 || voice->text[0] != 'R')) ||
        (image_operation(op) && (count < 2 || (voice->text[0] != 'R' && voice->text[0] != 'M')))) {
        return ESP_ERR_INVALID_RESPONSE;
    }

    size_t used = 0;
    while (used < capacity) {
        size_t n = 0;
        err = read_part(req, voice->packed + used, capacity - used, &n);
        if (err != ESP_OK) return err;
        if (!n) break;
        used += n;
    }
    if (used == capacity) {
        err = expect_eof(req);
        if (err != ESP_OK) return err;
    }
    if ((!used && !count) ||
        (length && length != prefix + (int64_t)used)) return ESP_ERR_INVALID_RESPONSE;
    ima_voice_decode(voice->packed, used, voice->output);
    voice->received = used * 2;
    return ESP_OK;
}

static esp_err_t receive_reply(request_t *req, operation_t op, voice_t *voice)
{
    if (voice) last_turn.stage = APP_LINK_WAIT;
    /* ESP-TLS WANT_READ may surface as EAGAIN before the poll deadline.
     * Continue reading this response. Never open or send the POST twice. */
    esp_err_t err;
    int64_t length;
    unsigned tries = poll_operation(op) ? POLL_READ_TRIES : 1;
    do {
        err = set_budget(req, voice ? VOICE_MS : CHECK_MS);
        if (err != ESP_OK) return err;
        length = esp_http_client_fetch_headers(req->client);
    } while (length == -ESP_ERR_HTTP_EAGAIN && --tries);
    if (length < 0) return io_failed(req, length);
    int status = esp_http_client_get_status_code(req->client);
    if (voice) {
        last_turn.http = status >= 100 && status <= 599 ? status : 0;
        last_turn.stage = status == 200 ? APP_LINK_RECEIVE : APP_LINK_STATUS;
    }
    if (status == 401 || status == 403) return APP_LINK_ERR_UNAUTHORIZED;
    if (status == 409 && (op == OP_PAUSE || op == OP_RESUME)) return APP_LINK_ERR_NO_TURN;
    // Bridges predating resume recognize /action but reject the new verb.
    if (status == 400 && op == OP_RESUME) return APP_LINK_ERR_LEGACY;
    if (status == 409) return APP_LINK_ERR_PIN_STATE;
    if (status == 422) return APP_LINK_ERR_SILENT;
    if (status == 429) return APP_LINK_ERR_RATE_LIMIT;
    if (poll_operation(op) && status == 202) return APP_LINK_ERR_PENDING;
    if ((poll_operation(op) || image_operation(op) || op == OP_BRIEF || req->turn[0]) && status == 404) {
        return APP_LINK_ERR_LEGACY;
    }
    if (poll_operation(op) && status == 503) return APP_LINK_ERR_NO_SYNC;
    if (status != 200) return APP_LINK_ERR_SERVER;
    if (poll_operation(op)) {
        _Static_assert((int)APP_USAGE_BYTES <= (int)APP_TEAM_BYTES, "increase the poll buffer");
        uint8_t *frame = req->snapshot->frame;
        const size_t size = op == OP_TEAM ? APP_TEAM_BYTES : APP_USAGE_BYTES;
        if (length && length != (int64_t)size) return ESP_ERR_INVALID_SIZE;
        err = read_exact(req, frame, size);
        if (err == ESP_OK) err = expect_eof(req);
        if (err == ESP_OK) {
            bool valid = op == OP_TEAM ? app_team_decode(frame, size, &req->snapshot->team)
                                       : app_usage_decode(frame, size, &req->snapshot->usage);
            if (!valid) err = ESP_ERR_INVALID_RESPONSE;
        }
        mbedtls_platform_zeroize(frame, size);
        return err;
    }
    if (voice) return read_voice(req, op, voice, length);
    if (op == OP_UNLOCK || op == OP_ENROLL) {
        err = read_exact(req, req->new_token, TOKEN_CHARS);
        if (err != ESP_OK) return err;
        if (strspn(req->new_token, HEX_LOWER) != TOKEN_CHARS) {
            return ESP_ERR_INVALID_RESPONSE;
        }
    } else {
        char reply[3];
        err = read_exact(req, reply, 2);
        if (err != ESP_OK) return err;
        if (op == OP_CHECK && !memcmp(reply, "ne", 2)) {
            err = read_exact(req, reply + 2, 1);
            if (err != ESP_OK) return err;
            if (reply[2] != 'w') return ESP_ERR_INVALID_RESPONSE;
            req->needs_setup = true;
        } else if (memcmp(reply, "ok", 2) != 0) {
            return ESP_ERR_INVALID_RESPONSE;
        }
    }
    return expect_eof(req);
}

static void wipe_header(esp_http_client_handle_t client, const char *key)
{
    char *header = NULL;
    if (esp_http_client_get_header(client, key, &header) == ESP_OK && header) {
        mbedtls_platform_zeroize(header, strlen(header));
    }
}

/* No shared credential access below this boundary. Each transaction owns
 * a separate HTTP client, URL, authentication header and response buffers. */
static esp_err_t transfer(request_t *req, operation_t op, const char *body, voice_t *voice)
{
    req->cancel = voice ? voice->cancel : NULL;
    esp_err_t err = app_link_wait_clock();
    if (err != ESP_OK) goto cleanup;
    if (esp_log_level_get("HTTP_CLIENT") > ESP_LOG_INFO) {
        /* Debug builds of esp_http_client trace entire outgoing headers. */
        err = ESP_ERR_INVALID_STATE;
        goto cleanup;
    }
    int budget = voice ? VOICE_MS : poll_operation(op) ? POLL_MS : CHECK_MS;
    req->deadline_us = esp_timer_get_time() + 1000LL * budget;
    req->config.url = req->url;
    req->config.method = HTTP_METHOD_POST;
    req->config.timeout_ms = budget < CONNECT_MS ? budget : CONNECT_MS;
    req->config.transport_type = HTTP_TRANSPORT_OVER_SSL;
    req->config.crt_bundle_attach = esp_crt_bundle_attach;
    req->config.disable_auto_redirect = true;
    req->config.max_authorization_retries = -1;
    /* Fixed-size replies can span multiple reads. This shrinks only the
     * HTTP scratch buffer, never the TLS record size. */
    req->config.buffer_size = poll_operation(op) ? 1024 : IO_CHUNK;
    req->config.buffer_size_tx = 1024;
    req->client = esp_http_client_init(&req->config);
    if (!req->client) {
        err = APP_LINK_ERR_TRANSPORT;
        goto cleanup;
    }
    int64_t start = esp_timer_get_time();
    err = send_request(req, voice, body);
    int64_t sent = esp_timer_get_time();
    if (err == ESP_OK) err = receive_reply(req, op, voice);
    if (voice) ESP_LOGI("jesnieco_timing", "connect+send %d ms reply %d ms",
                        (int)((sent-start)/1000), (int)((esp_timer_get_time()-sent)/1000));
cleanup:
    if (req->client) {
        wipe_header(req->client, "Authorization");
        if (req->turn[0]) wipe_header(req->client, turn_header);
        if (esp_http_client_cleanup(req->client) != ESP_OK && err == ESP_OK) {
            if (voice) last_turn.stage = APP_LINK_CLEANUP;
            err = APP_LINK_ERR_TRANSPORT;
        }
    }
    return err;
}

static esp_err_t request(operation_t op, const char *body, voice_t *voice, bool *needs_setup)
{
    request_t *req = calloc(1, sizeof(*req));
    esp_err_t err = req ? load_pair(req, op) : ESP_ERR_NO_MEM;
    if (err == ESP_OK && (op == OP_VOICE || op == OP_PAUSE || op == OP_RESUME)) {
        memcpy(req->turn, session.turn, sizeof(req->turn));
        if (op != OP_VOICE && !req->turn[0]) err = APP_LINK_ERR_NO_TURN;
    }
    if (op == OP_LOCK || op == OP_PAUSE) app_link_forget();
    if (!req) return err;
    if (err == ESP_OK) err = transfer(req, op, body, voice);
    if (err == ESP_OK) {
        if (needs_setup) *needs_setup = req->needs_setup;
        if (op == OP_UNLOCK || op == OP_ENROLL) {
            memcpy(session.token, req->new_token, sizeof(session.token));
            memcpy(session.host, req->host, sizeof(session.host));
        }
    }
    if (err == APP_LINK_ERR_UNAUTHORIZED || err == APP_LINK_ERR_PIN_STATE || req->needs_setup) {
        app_link_forget();
    }
    mbedtls_platform_zeroize(req, sizeof(*req));
    free(req);
    return err;
}

typedef struct {
    request_t request;
    app_link_usage_cb_t usage;
    app_link_team_cb_t team;
    uint32_t ticket;
} poll_job_t;

static void finish_poll(poll_job_t *job)
{
    poll_snapshot_t *snapshot = job->request.snapshot;
    esp_err_t status = transfer(&job->request, job->team ? OP_TEAM : OP_USAGE, NULL, NULL);
    mbedtls_platform_zeroize(&job->request, sizeof(job->request));
    if (job->team) job->team(job->ticket, status, status == ESP_OK ? &snapshot->team : NULL);
    else job->usage(job->ticket, status, status == ESP_OK ? &snapshot->usage : NULL);
    mbedtls_platform_zeroize(snapshot, sizeof(*snapshot));
    free(snapshot);
    mbedtls_platform_zeroize(job, sizeof(*job));
    free(job);
}

static void read_poll(void *ctx)
{
    for (;;) {
        poll_job_t *job;
        if (xQueueReceive(ctx, &job, portMAX_DELAY) == pdTRUE) finish_poll(job);
    }
}

/* Only the serialized session owner submits jobs. Keep NVS on its internal
 * stack and pass one owned pointer to a single, boot-lifetime HTTPS worker. */
static esp_err_t queue_poll(poll_job_t *job)
{
    static StaticQueue_t storage;
    static uint8_t item[sizeof(job)];
    static QueueHandle_t queue;
    if (!queue) {
        QueueHandle_t q = xQueueCreateStatic(1, sizeof(job), item, &storage);
        if (!q || xTaskCreateWithCaps(read_poll, "dashboard", 16384, q, 3, NULL,
                                     MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT) != pdPASS) {
            return ESP_ERR_NO_MEM;
        }
        queue = q;
    }
    return xQueueSend(queue, &job, 0) == pdTRUE ? ESP_OK : ESP_ERR_INVALID_STATE;
}

static esp_err_t start_poll(uint32_t ticket, uint64_t ack_id,
                            app_link_usage_cb_t usage, app_link_team_cb_t team)
{
    if (!ticket || (!usage && !team)) return ESP_ERR_INVALID_ARG;
    poll_job_t *job = calloc(1, sizeof(*job));
    if (!job) return ESP_ERR_NO_MEM;
    esp_err_t status = load_pair(&job->request, team ? OP_TEAM : OP_USAGE);
    if (status == ESP_OK) {
        /* Keep the wire frame and decoded titles out of internal RAM and both task stacks. */
        job->request.snapshot = heap_caps_malloc(sizeof(poll_snapshot_t), MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
        if (!job->request.snapshot) status = ESP_ERR_NO_MEM;
    }
    if (status == ESP_OK) {
        job->request.ack_id = ack_id;
        job->usage = usage;
        job->team = team;
        job->ticket = ticket;
        status = queue_poll(job);
        if (status == ESP_OK) return ESP_OK;
        free(job->request.snapshot);
    }
    mbedtls_platform_zeroize(job, sizeof(*job));
    free(job);
    return status;
}

esp_err_t app_link_usage_start(uint32_t ticket, app_link_usage_cb_t callback)
{
    return start_poll(ticket, 0, callback, NULL);
}

esp_err_t app_link_team_start(uint32_t ticket, app_link_team_cb_t callback)
{
    return app_link_center_start(ticket, 0, callback);
}

esp_err_t app_link_center_start(uint32_t ticket, uint64_t ack_id, app_link_team_cb_t callback)
{
    return start_poll(ticket, ack_id, NULL, callback);
}

esp_err_t app_link_check(void)
{
    return request(OP_CHECK, NULL, NULL, NULL);
}

esp_err_t app_link_pin_status(bool *needs_setup)
{
    if (!needs_setup) return ESP_ERR_INVALID_ARG;
    *needs_setup = false;
    return request(OP_CHECK, NULL, NULL, needs_setup);
}

esp_err_t app_link_unlock(const char *pin, bool enroll)
{
    app_link_forget();
    if (!pin || strlen(pin) != PIN_DIGITS || strspn(pin, "0123456789") != PIN_DIGITS) {
        return ESP_ERR_INVALID_ARG;
    }
    return request(enroll ? OP_ENROLL : OP_UNLOCK, pin, NULL, NULL);
}

esp_err_t app_link_lock(void)
{
    if (!session.token[0]) return ESP_OK;
    return request(OP_LOCK, NULL, NULL, NULL);
}

esp_err_t app_link_pause(void)
{
    return request(OP_PAUSE, NULL, NULL, NULL);
}

static esp_err_t talk(operation_t op, const void *input, size_t count, bool (*cancel)(void), int16_t *output,
                      size_t capacity_samples, size_t *out_samples, char *text, size_t text_capacity)
{
    last_turn = (app_link_turn_t){.stage = APP_LINK_PREPARE};
    if (out_samples) *out_samples = 0;
    if (text && text_capacity) text[0] = '\0';
    if (!session.token[0]) return APP_LINK_ERR_UNAUTHORIZED;
    if ((!input && op != OP_BRIEF) || !output || !capacity_samples || !out_samples || !text ||
        !text_capacity) return ESP_ERR_INVALID_ARG;
    const char *action = op == OP_ACTION ? input : NULL;
    const uint8_t *jpeg = image_operation(op) ? input : NULL;
    if (jpeg) {
        if (!cancel) return ESP_ERR_INVALID_ARG;
        if (count < 5 || count > MAX_JPEG_BYTES) return ESP_ERR_INVALID_SIZE;
        if (jpeg[0] != 0xff || jpeg[1] != 0xd8 || jpeg[2] != 0xff ||
            jpeg[count - 2] != 0xff || jpeg[count - 1] != 0xd9) {
            return ESP_ERR_INVALID_ARG;
        }
        if (cancel()) return ESP_ERR_INVALID_STATE;
    } else if (action) {
        if (!strcmp(action, "resume")) {
            op = OP_RESUME;
        } else if (strcmp(action, "allow") && strcmp(action, "deny") &&
                   strcmp(action, "poll") && strcmp(action, "next")) {
            return ESP_ERR_INVALID_ARG;
        }
    } else if (op == OP_VOICE) {
        if (!count) return ESP_ERR_INVALID_ARG;
        if (count > 16000 * 15 || count < 4000) return ESP_ERR_INVALID_SIZE;
    }
    /* Reuse a PSRAM buffer for the request and reply. Decoding two samples
     * per byte is bounded by half the caller's capacity in read_voice. */
    size_t packed_size = MAX_AUDIO_SAMPLES / 2;
    uint8_t *packed = heap_caps_malloc(packed_size, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
    if (!packed) return ESP_ERR_NO_MEM;
    voice_t voice = {
        .packed = packed,
        .jpeg = jpeg,
        .cancel = cancel,
        .bytes = op == OP_VOICE ? ima_voice_encode(input, count, packed) : count,
        .output = output,
        .capacity = capacity_samples < MAX_AUDIO_SAMPLES ? capacity_samples : MAX_AUDIO_SAMPLES,
        .text = text,
        .text_capacity = text_capacity,
    };
    wifi_ps_type_t prior;
    bool restore = esp_wifi_get_ps(&prior) == ESP_OK && prior != WIFI_PS_NONE &&
                   esp_wifi_set_ps(WIFI_PS_NONE) == ESP_OK;
    esp_err_t err = request(op, op == OP_BRIEF ? "" : action, &voice, NULL);
    if (restore) (void)esp_wifi_set_ps(prior);
    mbedtls_platform_zeroize(packed, packed_size);
    free(packed);
    if (err == ESP_OK && cancel && cancel()) err = ESP_ERR_INVALID_STATE;
    if (err == ESP_OK) {
        *out_samples = voice.received;
    } else {
        text[0] = '\0';
    }
    return err;
}

esp_err_t app_link_ask(const int16_t *input, size_t samples, int16_t *output,
                       size_t capacity_samples, size_t *out_samples,
                       char *text, size_t text_capacity)
{
    return talk(OP_VOICE, input, samples, NULL, output, capacity_samples, out_samples, text, text_capacity);
}

esp_err_t app_link_vision(const uint8_t *jpeg, size_t bytes, bool (*cancel)(void),
                          int16_t *output, size_t capacity_samples, size_t *out_samples,
                          char *text, size_t text_capacity)
{
    return talk(OP_VISION, jpeg, bytes, cancel, output, capacity_samples, out_samples, text, text_capacity);
}

esp_err_t app_link_analyze(const uint8_t *jpeg, size_t bytes, bool (*cancel)(void),
                           int16_t *output, size_t capacity_samples, size_t *out_samples,
                           char *text, size_t text_capacity)
{
    return talk(OP_ANALYZE, jpeg, bytes, cancel, output, capacity_samples, out_samples, text, text_capacity);
}

esp_err_t app_link_action(const char *action, int16_t *output, size_t capacity_samples,
                          size_t *out_samples, char *text, size_t text_capacity)
{
    return talk(OP_ACTION, action, 0, NULL, output, capacity_samples, out_samples, text, text_capacity);
}

esp_err_t app_link_brief(int16_t *output, size_t capacity_samples, size_t *out_samples,
                         char *text, size_t text_capacity)
{
    return talk(OP_BRIEF, NULL, 0, NULL, output, capacity_samples, out_samples, text, text_capacity);
}
