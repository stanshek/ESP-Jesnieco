// SPDX-License-Identifier: Apache-2.0
#include "app_link.h"
#include <assert.h>
#include <setjmp.h>

enum { LIMIT = 256 * 1024 };
static uint8_t image[LIMIT] = {0xff, 0xd8, 0xff, [LIMIT - 2] = 0xff, 0xd9};
static int16_t audio[16];
static size_t samples;
static char text[16];
typedef struct {
    const char *url;
    esp_err_t (*upload)(const uint8_t *, size_t, bool (*)(void), int16_t *, size_t,
                        size_t *, char *, size_t);
} photo_route_t;
static const photo_route_t *route;
static const char *host = "fixture.ts.net";
static const char *session_token_char = "b";
static const char turn_ticket[] = "0123456789abcdefabcdef0123456789";
static struct {
    void (*run)(void *);
    QueueHandle_t queue;
    jmp_buf blocked;
    bool fail_queue, fail_task, fail_alloc, running;
    unsigned attempts, queued, completed, callbacks;
    esp_err_t result;
} worker;

void *heap_caps_malloc(size_t size, unsigned flags)
{
    assert(flags == (MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT));
    return worker.fail_alloc ? NULL : malloc(size);
}

QueueHandle_t xQueueCreateStatic(unsigned length, size_t bytes, uint8_t *item, StaticQueue_t *storage)
{
    assert(!worker.run && length == 1 && bytes == sizeof(void *) && item && storage);
    if (worker.fail_queue) return NULL;
    *storage = (StaticQueue_t){.item = item};
    return storage;
}

int xTaskCreateWithCaps(void (*fn)(void *), const char *name, int stack, void *ctx,
                        int priority, void *task, unsigned caps)
{
    assert(!worker.run && fn && ctx && !task && stack == 16384 && priority == 3);
    assert(!strcmp(name, "dashboard") && caps == (MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT));
    ++worker.attempts;
    if (worker.fail_task) return 0;
    worker.run = fn;
    worker.queue = ctx;
    return pdPASS;
}

int xQueueSend(QueueHandle_t queue, const void *src, uint32_t timeout)
{
    assert(worker.run && queue == worker.queue && src && !timeout);
    if (queue->full) return 0;
    memcpy(queue->item, src, sizeof(void *));
    queue->full = true;
    ++worker.queued;
    return pdTRUE;
}

int xQueueReceive(QueueHandle_t queue, void *dst, uint32_t timeout)
{
    assert(queue == worker.queue && dst && timeout == portMAX_DELAY);
    // Yield back to the host only when the worker blocks for the next ticket.
    if (!queue->full) longjmp(worker.blocked, 1);
    memcpy(dst, queue->item, sizeof(void *));
    queue->full = false;
    return pdTRUE;
}

wifi_ps_type_t power_save = 1;
static struct http_mock {
    const char *url, *type, *auth, *action, *turn;
    size_t sent, expected, read, length;
    uint8_t reply[APP_TEAM_BYTES + 1];
    bool ack;
    int status, opens, writes, cancels;
    unsigned headers, reads, header_eagains, body_eagains, budgets;
    size_t stall_at;
    int64_t now_us, stall_us;
    bool cancel_on_open, cancel_on_write, cancel_on_read, locked, chunked;
    bool fail_open, fail_write, fail_read;
    bool expect_turn, fail_turn_header, offline;
} http;

bool app_link_online(void) { return !http.offline; }
int64_t esp_timer_get_time(void) { return http.now_us; }
esp_err_t app_link_wait_clock(void) { return http.offline ? APP_LINK_ERR_OFFLINE : ESP_OK; }
void esp_crt_bundle_attach(void) {}
esp_err_t nvs_get_blob(nvs_handle_t h, const char *key, void *data, size_t *n)
{
    assert(!worker.running);  // Keep flash access off the PSRAM stack.
    assert(h == 1 && !strcmp(key, "pair") && *n >= 66 + strlen(host));
    memset(data, 'a', 64);
    ((char *)data)[64] = 0;
    memcpy((char *)data + 65, host, strlen(host) + 1);
    *n = 66 + strlen(host);
    return ESP_OK;
}

esp_http_client_handle_t esp_http_client_init(const esp_http_client_config_t *cfg)
{
    assert(cfg->method == HTTP_METHOD_POST && cfg->transport_type == HTTP_TRANSPORT_OVER_SSL);
    assert(cfg->disable_auto_redirect && cfg->max_authorization_retries == -1);
    assert(cfg->crt_bundle_attach == esp_crt_bundle_attach && !strcmp(cfg->url, http.url));
    const char *path = strrchr(cfg->url, '/');
    bool poll = !strcmp(path, "/center") || !strcmp(path, "/usage");
    assert(cfg->buffer_size == (poll ? 1024 : 4096));
    assert(cfg->timeout_ms == 12000 && poll == worker.running);
    return &http;
}

esp_err_t esp_http_client_set_header(esp_http_client_handle_t h, const char *key, const char *value)
{
    if (!strcmp(key, "Authorization")) h->auth = value;
    else if (!strcmp(key, "Content-Type")) h->type = value;
    else if (!strcmp(key, "X-Jesnieco-Turn")) {
        assert(h->expect_turn && !h->turn && !strcmp(value, turn_ticket));
        if (h->fail_turn_header) return ESP_ERR_NO_MEM;
        h->turn = value;
    }
    else assert(false);
    return ESP_OK;
}

esp_err_t esp_http_client_get_header(esp_http_client_handle_t h, const char *key, char **out)
{
    if (!strcmp(key, "Authorization")) *out = (char *)h->auth;
    else {
        assert(!strcmp(key, "X-Jesnieco-Turn"));
        *out = (char *)h->turn;
    }
    return ESP_OK;
}

esp_err_t esp_http_client_set_timeout_ms(esp_http_client_handle_t h, int ms)
{
    assert(h == &http && ms > 0 && ms <= 120000);
    if (worker.running) {
        assert(ms <= 20000 - h->now_us / 1000);
        ++h->budgets;
    }
    return ESP_OK;
}

esp_err_t esp_http_client_open(esp_http_client_handle_t h, int bytes)
{
    assert(!h->locked && ++h->opens == 1 && bytes >= 0);
    assert(h->expect_turn == (h->turn != NULL));
    bool unlock = strstr(h->url, "/unlock") != NULL;
    assert(!strncmp(h->auth, "Bearer ", 7) && strlen(h->auth) == 71);
    assert(strspn(h->auth + 7, unlock ? "a" : session_token_char) == 64);
    if (!strcmp(h->url, route->url)) assert(!strcmp(h->type, "image/jpeg") && bytes == LIMIT);
    else if (strstr(h->url, "/voice")) assert(!strcmp(h->type, "audio/x-ima-adpcm") && bytes == 2000);
    else if (h->ack) {
        assert(strstr(h->url, "/center") && !h->turn && !h->action);
        assert(!strcmp(h->type, "application/octet-stream") && bytes == 8);
    } else {
        assert((h->action != NULL) == (strstr(h->url, "/action") != NULL));
        assert(!strcmp(h->type, "application/octet-stream") &&
               bytes == (unlock ? 6 : h->action ? (int)strlen(h->action) : 0));
    }
    h->expected = (size_t)bytes;
    h->locked = h->cancel_on_open;
    if (h->fail_open) return ESP_ERR_TIMEOUT;
    return ESP_OK;
}

int esp_http_client_write(esp_http_client_handle_t h, const char *src, int n)
{
    assert(!h->locked && n > 0 && n <= 4096 && h->sent + (size_t)n <= h->expected);
    if (h->fail_write) return -1;
    if (!strcmp(h->url, route->url)) assert(!memcmp(src, image + h->sent, (size_t)n));
    if (h->action) assert(!memcmp(src, h->action + h->sent, (size_t)n));
    if (h->ack) {
        const uint8_t id[8] = {0x78, 0, 0x56, 0, 0x34, 0, 0x12, 0x80};
        assert(!memcmp(src, id + h->sent, (size_t)n));
        if (!h->sent) n = 3;
    }
    if (!h->writes++ && n == 4096) n = 127;  // A short write must resume at byte 127.
    h->sent += (size_t)n;
    h->locked = h->cancel_on_write;
    return n;
}

int64_t esp_http_client_fetch_headers(esp_http_client_handle_t h)
{
    assert(h->sent == h->expected);
    ++h->headers;
    assert(h->headers <= (worker.running ? 3u : 1u));
    if (h->headers <= h->header_eagains) {
        h->now_us += h->stall_us;
        return -ESP_ERR_HTTP_EAGAIN;
    }
    return h->chunked ? 0 : (int64_t)h->length;
}
int esp_http_client_get_status_code(esp_http_client_handle_t h) { return h->status; }
int esp_http_client_read(esp_http_client_handle_t h, char *dst, int n)
{
    assert(!h->locked && n > 0);
    ++h->reads;
    if (h->read == h->stall_at && h->body_eagains) {
        --h->body_eagains;
        h->now_us += h->stall_us;
        return -ESP_ERR_HTTP_EAGAIN;
    }
    if (h->fail_read) return -1;
    if (h->read == h->length) return 0;
    *dst = (char)h->reply[h->read++];  // Split every field, including the length.
    h->locked = h->cancel_on_read;
    return 1;
}
bool esp_http_client_is_complete_data_received(esp_http_client_handle_t h) { return h->read == h->length; }
esp_err_t esp_http_client_cleanup(esp_http_client_handle_t h)
{
    assert(h->auth && !h->auth[0]);
    assert(!h->turn || !h->turn[0]);
    h->auth = h->type = h->turn = NULL;
    return ESP_OK;
}

static bool cancel(void) { ++http.cancels; return http.locked; }
static void setup(char kind)
{
    http = (struct http_mock){
        .url = route->url, .status = 200,
        .reply = {3, 0, 0, 0, (uint8_t)kind, 'o', 'k', 0x70}, .length = 8,
    };
    text[0] = '!';
    samples = 99;
}
static void unlock(void)
{
    setup('R');
    char url[280];
    snprintf(url, sizeof(url), "https://%s/unlock", host);
    http.url = url;
    memset(http.reply, *session_token_char, 64);
    http.length = 64;
    assert(app_link_unlock("000000", false) == ESP_OK);
    http.url = NULL;
}
static void check(size_t bytes, esp_err_t expected)
{
    assert(route->upload(image, bytes, cancel, audio, 16, &samples, text, sizeof(text)) == expected);
    assert(power_save == 1);
    if (expected != ESP_OK) assert(!samples && !text[0]);
}

static void check_photo_route(const photo_route_t *target)
{
    route = target;
    app_link_forget();
    setup('R');
    check(LIMIT, APP_LINK_ERR_UNAUTHORIZED);
    assert(!http.opens);
    const int rejected[] = {401, 403};
    for (size_t i = 0; i < sizeof(rejected) / sizeof(rejected[0]); ++i) {
        unlock();
        setup('R');
        http.status = rejected[i];
        check(LIMIT, APP_LINK_ERR_UNAUTHORIZED);
        assert(http.opens == 1);
        setup('R');
        check(LIMIT, APP_LINK_ERR_UNAUTHORIZED);
        assert(!http.opens);
    }
    unlock();
    for (const char *p = "AWQX"; *p; ++p) {
        setup(*p);
        check(LIMIT, ESP_ERR_INVALID_RESPONSE);
    }
    setup('R');
    check(LIMIT + 1, ESP_ERR_INVALID_SIZE);
    check(0, ESP_ERR_INVALID_SIZE);
    check(4, ESP_ERR_INVALID_SIZE);
    check(8, ESP_ERR_INVALID_ARG);
    image[2] = 0;
    check(LIMIT, ESP_ERR_INVALID_ARG);
    image[2] = 0xff;
    assert(route->upload(image, LIMIT, NULL, audio, 16, &samples, text, sizeof(text)) == ESP_ERR_INVALID_ARG);
    assert(!http.opens);
    http.locked = true;
    check(LIMIT, ESP_ERR_INVALID_STATE);
    assert(!http.opens);
    setup('R');
    http.cancel_on_open = true;
    check(LIMIT, ESP_ERR_INVALID_STATE);
    assert(http.opens == 1 && http.sent == 0);
    setup('R');
    http.cancel_on_write = true;
    check(LIMIT, ESP_ERR_INVALID_STATE);
    assert(http.writes == 1 && http.sent == 127);
    setup('R');
    http.cancel_on_read = true;
    check(LIMIT, ESP_ERR_INVALID_STATE);
    assert(http.read == 1);
    setup('R');
    http.header_eagains = 1;
    check(LIMIT, ESP_ERR_TIMEOUT);
    assert(http.headers == 1 && http.opens == 1);
    assert(app_link_last_turn().stage == APP_LINK_WAIT && !app_link_last_turn().http);
    setup('R');
    http.fail_open = true;
    check(LIMIT, ESP_ERR_TIMEOUT);
    assert(app_link_last_turn().stage == APP_LINK_CONNECT && http.opens == 1 && !http.sent);
    setup('R');
    http.fail_write = true;
    check(LIMIT, APP_LINK_ERR_TRANSPORT);
    assert(app_link_last_turn().stage == APP_LINK_SEND && !app_link_last_turn().http && http.opens == 1);
    setup('R');
    http.fail_read = true;
    check(LIMIT, APP_LINK_ERR_TRANSPORT);
    assert(app_link_last_turn().stage == APP_LINK_RECEIVE && app_link_last_turn().http == 200);
    assert(http.opens == 1 && http.sent == LIMIT);
    setup('R');
    http.status = 404;
    check(LIMIT, APP_LINK_ERR_LEGACY);
    assert(http.opens == 1);  // Never retry a missing route through another reader.
    setup('R');
    http.status = 307;
    check(LIMIT, APP_LINK_ERR_SERVER);
    assert(http.opens == 1);
    setup('R');
    http.status = 503;
    check(LIMIT, APP_LINK_ERR_SERVER);
    assert(app_link_last_turn().stage == APP_LINK_STATUS && app_link_last_turn().http == 503);
    setup('R');
    http.status = 400;
    check(LIMIT, APP_LINK_ERR_SERVER);
    assert(app_link_last_turn().http == 400 && http.opens == 1);
    setup('R');
    check(2, ESP_ERR_INVALID_SIZE);
    assert(!http.opens && !app_link_last_turn().http && app_link_last_turn().stage == APP_LINK_PREPARE);
    setup('R');
    http.reply[5] = 0xff;
    check(LIMIT, ESP_ERR_INVALID_RESPONSE);
    setup('R');
    http.reply[0] = 1;
    check(LIMIT, ESP_ERR_INVALID_RESPONSE);
    setup('R');
    check(LIMIT, ESP_OK);
    assert(!strcmp(text, "Rok") && samples == 2 && audio[0] == 11);
    assert(http.sent == LIMIT && http.cancels >= http.writes);
    setup('M');
    http.chunked = true;
    http.length = 7;
    check(LIMIT, ESP_OK);
    assert(!strcmp(text, "Mok") && samples == 0);
}

enum { ITEMS = 12 + 8 * 28, QUOTAS = ITEMS + 24 * 76 };
static const uint8_t team_frame[APP_TEAM_BYTES] = {
    'A', 'I', 'C', '3', 23, 59, 7, 3, 0x12, 0x34, 0x56, 0xf8,
    [12] = 2, 5, 0xe7, 3, 0, 0, 2, 0, 0, 1, 0xff, 0xff,
    [27] = 1, [34] = 1,
    [40] = 3, 1, 0, 0, 1, 0, 0, 0, 0, 0, 8, 1,
    [55] = 7, 0xfe, 0xff, 0, 0x80, 1,
    [68] = 5, 4, [83] = 1, [92] = 1,
    [96] = 2, 5, 2, 0, 1, 0, 0, 0, 0, 0, 4, 0, 3, 2, 1, 1,
    [112] = 0x12, 0x34, 0x56, 0x78,
    [ITEMS] = 1, [ITEMS + 8] = 1, 1, 0xff, 0xff, 0xe6, 0xa0, 0xb8,
    [ITEMS + 76] = 2, [ITEMS + 76 + 8] = 3, 2,
    [ITEMS + 152] = 3, [ITEMS + 152 + 8] = 0, 3,
    [ITEMS + 228] = 4, [ITEMS + 228 + 8] = 0, 4,
    [ITEMS + 304] = 5, [ITEMS + 304 + 8] = 0, 5,
    [ITEMS + 380] = 0x78, 0, 0x56, 0, 0x34, 0, 0x12, 0x80, 2, 6, 4, 1, 'J', 'o', 'b',
    [ITEMS + 456] = 7, [ITEMS + 456 + 8] = 0, 7,
    [QUOTAS] = 1, 0, 100, 0, 0x34, 0x12, 0, 0, '5', 'h',
    [QUOTAS + 44] = 2, 100, 0, 1, 0xff, 0xff, 0xff, 0xff, 'P', 'r', 'o',
    [QUOTAS + 88] = 4, 255, 255, 0, 0xff, 0xff, 0xff, 0xff,
    [QUOTAS + 88 + 24] = 0xc2, 0xa5, '3', '.', '5', '0',
};

static void reject(const uint8_t *frame, size_t n)
{
    app_team_t team;
    memset(&team, 0xff, sizeof(team));
    assert(!app_team_decode(frame, n, &team));
    const uint8_t zero[sizeof(team)] = {0};
    assert(!memcmp(&team, zero, sizeof(team)));
}

static void check_team_wire(void)
{
    uint8_t bytes[APP_TEAM_BYTES + 1] = {0};
    uint8_t *frame = bytes + 1;  // Deliberately unaligned.
    memcpy(frame, team_frame, sizeof(team_frame));
    app_team_t team;
    assert(APP_TEAM_ROWS == 8 && APP_TEAM_BYTES == 2412 && app_team_decode(frame, APP_TEAM_BYTES, &team));
    assert(team.hour == 23 && team.minute == 59 && team.event == UINT32_C(0xf8563412));
    assert(team.rows[0].state == APP_TEAM_RUNNING && team.rows[0].kind == APP_TEAM_KIND_CODE &&
           team.rows[0].running == 999 && team.rows[0].failed == 2 && team.rows[0].done == 256 &&
           team.rows[0].age == 65535 && team.rows[1].state == APP_TEAM_WAITING &&
           team.rows[1].waiting == 1 && team.rows[1].age == 264 && team.rows[2].state == APP_TEAM_DONE);
    assert(team.rows[1].waiting_event == UINT32_C(0x8000fffe));
    assert(team.rows[3].state == APP_TEAM_RUNNING && team.rows[3].remote_total == 3 &&
           team.rows[3].remote_online == 2 && team.rows[3].local_ready == 1 &&
           team.rows[3].waiting_event == UINT32_C(0x78563412));
    assert(team.rows[0].interrupted == 1 && team.rows[1].approval == 1 && team.rows[2].fresh == 1);
    assert(team.rows[1].flags == (APP_TEAM_PRESENT | APP_TEAM_PROCESS | APP_TEAM_OPEN));
    assert(team.item_count == 7 && team.quota_count == 3);
    assert(team.items[0].type == APP_ITEM_APPROVAL && team.items[0].age == UINT16_MAX &&
           !strcmp(team.items[0].title, "核") && team.items[0].source == 1);
    assert(team.items[5].id == UINT64_C(0x8012003400560078) && team.items[5].age == 260 &&
           team.items[5].type == APP_ITEM_FRESH && !strcmp(team.items[5].title, "Job"));
    assert(team.quotas[0].provider == APP_QUOTA_CODEX && !team.quotas[0].remaining &&
           team.quotas[0].threshold == 100 && team.quotas[0].reset_minutes == 0x1234 &&
           !strcmp(team.quotas[0].label, "5h"));
    assert(team.quotas[1].flags == APP_QUOTA_STALE && team.quotas[1].reset_minutes == UINT32_MAX);
    assert(team.quotas[2].remaining == APP_QUOTA_UNKNOWN && team.quotas[2].threshold == 255 &&
           !strcmp(team.quotas[2].amount, "¥3.50"));
    assert(!app_team_decode(frame, APP_TEAM_BYTES, NULL));
    reject(NULL, APP_TEAM_BYTES);
    reject(frame, APP_TEAM_BYTES - 1);
    reject(bytes, sizeof(bytes));
    const unsigned invalid[][2] = {
        {3, '2'}, {4, 24}, {5, 60}, {6, 25}, {7, 9}, {12, 6}, {41, 6},
        {14, 0xe8}, {17, 4}, {19, 4}, {21, 4}, {24, 1}, {53, 1}, {82, 1},
        {27, 0}, {27, 9}, {55, 3}, {28, 1}, {38, 1}, {60, 2}, {34, 3}, {93, 4},
        {108, 1}, {109, 4}, {110, 2}, {96, 0}, {40, 1}, {44, 0}, {92, 0},
        {ITEMS, 0}, {ITEMS, 2}, {ITEMS + 8, 8}, {ITEMS + 8, 7}, {ITEMS + 9, 0},
        {ITEMS + 9, 2}, {ITEMS + 9, 8}, {ITEMS + 76 + 8, 1}, {ITEMS + 228 + 9, 3},
        {ITEMS + 12, 0xc0}, {ITEMS + 12, 0xed}, {ITEMS + 13, 0x7f}, {ITEMS + 14, 0x0a},
        {ITEMS + 16, 'x'}, {ITEMS + 76 * 7, 1}, {QUOTAS, 0}, {QUOTAS, 5},
        {QUOTAS + 1, 101}, {QUOTAS + 2, 254}, {QUOTAS + 3, 2}, {QUOTAS + 8, 0},
        {QUOTAS + 88 + 24, 0xf5}, {QUOTAS + 88 + 25, 0x80}, {APP_TEAM_BYTES - 1, 1},
    };
    for (size_t i = 0; i < sizeof(invalid) / sizeof(invalid[0]); ++i) {
        unsigned off = invalid[i][0];
        frame[off] = invalid[i][1];
        reject(frame, APP_TEAM_BYTES);
        frame[off] = team_frame[off];
    }
    memset(frame + ITEMS + 12, 'x', APP_TEAM_TITLE);
    memset(frame + QUOTAS + 8, 'y', APP_QUOTA_LABEL);
    memset(frame + QUOTAS + 24, 'z', APP_QUOTA_AMOUNT);
    assert(app_team_decode(frame, APP_TEAM_BYTES, &team));
    assert(strlen(team.items[0].title) == APP_TEAM_TITLE && strlen(team.quotas[0].label) == APP_QUOTA_LABEL &&
           strlen(team.quotas[0].amount) == APP_QUOTA_AMOUNT);
    frame[ITEMS + 75] = 0xe4;
    reject(frame, APP_TEAM_BYTES);
    memset(frame + 4, 0, APP_TEAM_BYTES - 4);
    assert(app_team_decode(frame, APP_TEAM_BYTES, &team) && !team.event);
    uint8_t *t3 = frame + 96;
    t3[15] = APP_TEAM_PRESENT;
    t3[12] = 255;  // Configured, all disconnected.
    assert(app_team_decode(frame, APP_TEAM_BYTES, &team) && team.rows[3].remote_total == 255);
    t3[13] = 255;
    reject(frame, APP_TEAM_BYTES);
    t3[0] = APP_TEAM_IDLE;
    assert(app_team_decode(frame, APP_TEAM_BYTES, &team) && team.rows[3].remote_online == 255);
    t3[13] = 0;
    reject(frame, APP_TEAM_BYTES);
    t3[12] = 0;
    t3[14] = 1;
    assert(app_team_decode(frame, APP_TEAM_BYTES, &team) && team.rows[3].local_ready);
    t3[0] = APP_TEAM_UNAVAILABLE;
    reject(frame, APP_TEAM_BYTES);
    t3[14] = 0;
    for (unsigned i = 0; i < APP_TEAM_ROWS; ++i) {
        uint8_t *row = frame + 12 + 28 * i;
        row[15] = APP_TEAM_PRESENT;
        row[0] = APP_TEAM_WAITING;
        row[1] = APP_TEAM_KIND_CHAT;
        row[4] = 1;
        row[14] = i == 3;
        assert(app_team_decode(frame, APP_TEAM_BYTES, &team) && !team.rows[i].waiting_event);
        memset(row + 16, 0xff, 4);
        assert(app_team_decode(frame, APP_TEAM_BYTES, &team) && team.rows[i].waiting_event == UINT32_MAX);
        memset(row, 0, 28);
    }
    frame[27] = APP_TEAM_PRESENT;
    for (int state = APP_TEAM_UNAVAILABLE; state <= APP_TEAM_IDLE; ++state) {
        frame[12] = (uint8_t)state;
        assert(app_team_decode(frame, APP_TEAM_BYTES, &team));
        for (int off = 13; off < 24; ++off) {
            frame[off] = 1;
            reject(frame, APP_TEAM_BYTES);
            frame[off] = 0;
        }
    }
    for (int state = APP_TEAM_RUNNING; state <= APP_TEAM_DONE; ++state) {
        frame[12] = (uint8_t)state;
        frame[13] = APP_TEAM_KIND_JOB;
        reject(frame, APP_TEAM_BYTES);
        int count = 14 + 2 * (state - APP_TEAM_RUNNING);
        frame[count] = 1;
        assert(app_team_decode(frame, APP_TEAM_BYTES, &team));
        frame[count] = 0;
    }
}

static void on_team(uint32_t ticket, esp_err_t status, const app_team_t *team)
{
    assert(ticket == 91 && status == worker.result && !http.auth && !worker.callbacks++);
    assert((status == ESP_OK) == (team != NULL));
    if (team) assert(team->rows[0].running == 999 && team->event == UINT32_C(0xf8563412) &&
                     team->rows[3].remote_online == 2 && team->rows[3].waiting_event == UINT32_C(0x78563412));
}

/* Exercise the actual bridge encoder with synthetic metadata before and after
 * a local receipt. The source's native unread count must not change. */
static void check_bridge_frames(void)
{
    uint8_t buffer[APP_TEAM_BYTES];
    app_team_t team;
    for (unsigned pass = 0; pass < 2; ++pass) {
        assert(fread(buffer, 1, sizeof(buffer), stdin) == sizeof(buffer));
        assert(app_team_decode(buffer, sizeof(buffer), &team));
        assert(team.hour == 12 && team.minute == 34 && team.item_count == 3 - pass);
        assert(team.rows[0].approval == 1 && team.rows[0].waiting == 1 && team.rows[0].done == 1);
        assert(team.rows[1].flags == (APP_TEAM_PRESENT | APP_TEAM_PROCESS | APP_TEAM_OPEN));
        assert(team.rows[1].fresh == 1 - pass && team.rows[3].remote_online == 1);
        assert(team.items[0].type == APP_ITEM_APPROVAL && !strcmp(team.items[0].title, "测试"));
        assert(team.items[1].type == APP_ITEM_UNREAD && team.items[1].age == 2);
        if (!pass) assert(team.items[2].type == APP_ITEM_FRESH && team.items[2].id == 3);
        assert(team.quota_count == 3 && team.quotas[0].remaining == 18 && team.quotas[0].threshold == 25);
        assert(team.quotas[0].reset_minutes == 2 && team.quotas[1].remaining == APP_QUOTA_UNKNOWN);
        assert(team.quotas[2].provider == APP_QUOTA_DEEPSEEK && !strcmp(team.quotas[2].amount, "¥1.23"));
    }
    assert(getchar() == EOF && !ferror(stdin));
}

static void on_usage(uint32_t ticket, esp_err_t status, const app_usage_t *usage)
{
    assert(ticket == 92 && status == worker.result && !http.auth && !worker.callbacks++);
    assert((status == ESP_OK) == (usage != NULL));
    if (usage) assert(usage->active == 2 && !usage->flags);
}

static void finish_poll(const char *name, esp_err_t expected)
{
    app_link_turn_t before = app_link_last_turn();
    assert(worker.run && worker.queue->full && !http.opens);
    assert(!strcmp(strrchr(http.url, '/') + 1, name));
    worker.callbacks = 0;
    worker.result = expected;
    if (setjmp(worker.blocked) == 0) {
        worker.running = true;
        worker.run(worker.queue);
        assert(false); // The dashboard worker must stay alive between requests.
    }
    worker.running = false;
    ++worker.completed;
    assert(!worker.queue->full && worker.queued == worker.completed);
    assert(worker.callbacks == 1 && http.opens == 1);
    assert(http.ack ? http.writes == 2 && http.sent == 8 : !http.writes && !http.sent);
    assert(http.budgets == http.headers + http.reads + http.writes);
    assert(before.stage == app_link_last_turn().stage && before.http == app_link_last_turn().http);
}

static void setup_center(bool ack)
{
    http = (struct http_mock){
        .url = "https://fixture.ts.net/center", .status = 200, .length = sizeof(team_frame)
    };
    memcpy(http.reply, team_frame, sizeof(team_frame));
    http.ack = ack;
    assert((ack ? app_link_center_start(91, UINT64_C(0x8012003400560078), on_team) :
                  app_link_team_start(91, on_team)) == ESP_OK);
}

static void setup_team(void)
{
    setup_center(false);
}

static void setup_usage(void)
{
    http = (struct http_mock){
        .url = "https://fixture.ts.net/usage", .status = 200, .length = APP_USAGE_BYTES,
        .reply = {'T', 'O', 'K', '2', [124] = 2, 2},
    };
    assert(app_link_usage_start(92, on_usage) == ESP_OK);
}

static void check_polls(void)
{
    app_link_forget();
    assert(app_link_team_start(0, on_team) == ESP_ERR_INVALID_ARG);
    assert(app_link_team_start(91, NULL) == ESP_ERR_INVALID_ARG);
    assert(app_link_team_start(91, on_team) == APP_LINK_ERR_UNAUTHORIZED);
    assert(app_link_center_start(91, 1, on_team) == APP_LINK_ERR_UNAUTHORIZED);
    assert(!worker.run && !worker.callbacks);
    unlock();
    worker.fail_alloc = true;
    assert(app_link_center_start(91, 1, on_team) == ESP_ERR_NO_MEM && !worker.attempts);
    worker.fail_alloc = false;
    worker.fail_queue = true;
    assert(app_link_usage_start(92, on_usage) == ESP_ERR_NO_MEM && !worker.attempts);
    worker.fail_queue = false;
    worker.fail_task = true;
    assert(app_link_team_start(91, on_team) == ESP_ERR_NO_MEM && !worker.run && !worker.callbacks);
    assert(app_link_usage_start(92, on_usage) == ESP_ERR_NO_MEM && !worker.run && !worker.callbacks);
    assert(worker.attempts == 2 && !worker.queued);
    worker.fail_task = false;
    setup_usage();
    // A full queue must neither overwrite the accepted ticket nor notify the rejected one.
    assert(app_link_team_start(93, on_team) == ESP_ERR_INVALID_STATE);
    assert(!worker.callbacks && worker.queued == 1);
    finish_poll("usage", ESP_OK);
    setup_team();
    assert(app_link_usage_start(94, on_usage) == ESP_ERR_INVALID_STATE);
    assert(worker.callbacks == 1 && worker.queued == 2);
    finish_poll("center", ESP_OK);
    setup_team();
    http.chunked = true;
    finish_poll("center", ESP_OK);
    setup_team();
    http.length--;
    finish_poll("center", ESP_ERR_INVALID_SIZE);
    setup_team();
    http.chunked = true;
    http.length--;
    finish_poll("center", ESP_ERR_INVALID_RESPONSE);
    setup_team();
    http.chunked = true;
    http.length++;
    finish_poll("center", ESP_ERR_INVALID_SIZE);
    setup_team();
    http.reply[38] = 1;
    finish_poll("center", ESP_ERR_INVALID_RESPONSE);
    setup_team();
    http.reply[3] = '1';
    http.length = 72;
    finish_poll("center", ESP_ERR_INVALID_SIZE);
    setup_team();
    http.reply[APP_TEAM_BYTES - 1] = 1;
    finish_poll("center", ESP_ERR_INVALID_RESPONSE);
    setup_team();
    http.header_eagains = 4;
    finish_poll("center", ESP_ERR_TIMEOUT);
    assert(http.headers == 3 && !http.reads);
    setup_team();
    http.header_eagains = 1;
    http.stall_us = 4000000;
    finish_poll("center", ESP_OK);
    assert(http.headers == 2 && http.read == APP_TEAM_BYTES);
    setup_team();
    http.body_eagains = 4;
    finish_poll("center", ESP_ERR_TIMEOUT);
    assert(http.headers == 1 && http.reads == 3 && !http.read);
    setup_team();
    http.stall_at = 11;
    http.body_eagains = 1;
    http.stall_us = 9000000;
    finish_poll("center", ESP_OK);
    assert(http.headers == 1 && http.reads == APP_TEAM_BYTES + 2);
    setup_center(true);
    http.header_eagains = 1;
    finish_poll("center", ESP_OK);
    assert(http.headers == 2);
    setup_center(true);
    http.status = 401;
    finish_poll("center", APP_LINK_ERR_UNAUTHORIZED);
    const int statuses[][2] = {
        {404, APP_LINK_ERR_LEGACY}, {202, APP_LINK_ERR_PENDING}, {503, APP_LINK_ERR_NO_SYNC},
        {401, APP_LINK_ERR_UNAUTHORIZED}, {403, APP_LINK_ERR_UNAUTHORIZED}, {307, APP_LINK_ERR_SERVER},
    };
    for (size_t i = 0; i < sizeof(statuses) / sizeof(statuses[0]); ++i) {
        setup_team();
        http.status = statuses[i][0];
        finish_poll("center", statuses[i][1]);
        setup_usage();
        http.status = statuses[i][0];
        finish_poll("usage", statuses[i][1]);
    }

    // The queued job keeps its original credentials. Its rejection cannot erase a newer session.
    setup_team();
    struct http_mock stale = http;
    session_token_char = "c";
    unlock();
    http = stale;
    http.status = 401;
    session_token_char = "b";
    finish_poll("center", APP_LINK_ERR_UNAUTHORIZED);
    session_token_char = "c";
    setup_usage();
    finish_poll("usage", ESP_OK);

    // Each failed poll reports once with no snapshot. The next poll can use the same session.
    setup_usage();
    http.header_eagains = 4;
    finish_poll("usage", ESP_ERR_TIMEOUT);
    assert(http.headers == 3 && !http.reads);
    setup_usage();
    http.header_eagains = 1;
    http.stall_us = 20000000;
    finish_poll("usage", ESP_ERR_TIMEOUT);
    assert(http.headers == 1 && !http.reads);
    setup_usage();
    http.header_eagains = http.body_eagains = 1;
    http.stall_us = 6500000;
    http.stall_at = 37;
    finish_poll("usage", ESP_OK);
    assert(http.headers == 2 && http.reads == APP_USAGE_BYTES + 2);
    setup_usage();
    http.stall_at = 37;
    http.body_eagains = 4;
    finish_poll("usage", ESP_ERR_TIMEOUT);
    assert(http.headers == 1 && http.reads == 40 && http.read == 37);
    setup_usage();
    http.header_eagains = http.body_eagains = 1;
    http.stall_us = 10000000;
    finish_poll("usage", ESP_ERR_TIMEOUT);
    assert(http.headers == 2 && http.reads == 1);
    setup_usage();
    http.chunked = true;
    finish_poll("usage", ESP_OK);
    setup_usage();
    http.fail_read = true;
    finish_poll("usage", APP_LINK_ERR_TRANSPORT);
    setup_usage();
    http.length--;
    finish_poll("usage", ESP_ERR_INVALID_SIZE);
    setup_usage();
    http.reply[124] = 0;
    finish_poll("usage", ESP_ERR_INVALID_RESPONSE);
    setup_usage();
    finish_poll("usage", ESP_OK);
}

static void setup_brief(char kind)
{
    setup(kind);
    http.url = "https://fixture.ts.net/brief";
}

static void brief(esp_err_t expected)
{
    assert(app_link_brief(audio, 16, &samples, text, sizeof(text)) == expected);
    assert(!http.writes && !http.sent && power_save == 1);
    if (expected != ESP_OK) assert(!samples && !text[0]);
}

static void check_briefs(void)
{
    for (const char *p = "MAWQX"; *p; ++p) {
        setup_brief(*p);
        brief(ESP_ERR_INVALID_RESPONSE);
    }
    setup_brief('R');
    http.reply[0] = 1;
    brief(ESP_ERR_INVALID_RESPONSE);
    setup_brief('R');
    http.reply[0] = 0;
    brief(ESP_ERR_INVALID_RESPONSE);
    setup_brief('R');
    http.reply[5] = 0xff;
    brief(ESP_ERR_INVALID_RESPONSE);
    setup_brief('R');
    http.status = 404;
    brief(APP_LINK_ERR_LEGACY);
    setup_brief('R');
    http.status = 503;
    brief(APP_LINK_ERR_SERVER);
    setup_brief('R');
    http.header_eagains = 1;
    brief(ESP_ERR_TIMEOUT);
    assert(http.opens == 1 && app_link_last_turn().stage == APP_LINK_WAIT);
    setup_brief('R');
    http.body_eagains = 1;
    brief(ESP_ERR_TIMEOUT);
    assert(http.opens == 1 && http.reads == 1 && app_link_last_turn().stage == APP_LINK_RECEIVE);
    setup_brief('R');
    http.chunked = true;
    http.length = 7;
    brief(ESP_OK);
    assert(!samples && !strcmp(text, "Rok") && http.opens == 1);
    setup_brief('R');
    http.status = 401;
    brief(APP_LINK_ERR_UNAUTHORIZED);
    setup_brief('R');
    brief(APP_LINK_ERR_UNAUTHORIZED);
    assert(!http.opens);

    // Exercise the longest accepted DNS name with the new URLs.
    char longest[254], url[280];
    memset(longest, 'a', 246);
    longest[63] = longest[127] = longest[191] = '.';
    memcpy(longest + 246, ".ts.net", 8);
    host = longest;
    unlock();
    setup_team();
    snprintf(url, sizeof(url), "https://%s/center", host);
    http.url = url;
    finish_poll("center", ESP_OK);
    setup_brief('R');
    snprintf(url, sizeof(url), "https://%s/brief", host);
    http.url = url;
    brief(ESP_OK);
    assert(!strcmp(text, "Rok") && samples == 2 && audio[0] == 11 && http.opens == 1);
    host = "fixture.ts.net";
    http.url = NULL;
}

static void action(const char *verb, esp_err_t expected)
{
    http.url = "https://fixture.ts.net/action";
    http.action = verb;
    assert(app_link_action(verb, audio, 16, &samples, text, sizeof(text)) == expected);
    if (expected != ESP_OK) assert(!text[0] && !samples);
    if (http.opens) assert(http.opens == 1 && http.writes == 1 && http.sent == strlen(verb));
}

static void expect_locked(void)
{
    setup('R');
    action("poll", APP_LINK_ERR_UNAUTHORIZED);
    assert(!http.opens);
}

static void setup_pause(void)
{
    http = (struct http_mock){
        .url = "https://fixture.ts.net/pause", .status = 200, .expect_turn = true,
        .reply = {'o', 'k'}, .length = 2,
    };
}

static void check_turns(void)
{
    unlock();
    int16_t silence[4000] = {0};
    char ticket[sizeof(turn_ticket)];
    memcpy(ticket, turn_ticket, sizeof(ticket));
    app_link_set_turn(ticket);
    memset(ticket, 0, sizeof(ticket));  // The owner can reuse its input immediately.
    setup('W');
    http.url = "https://fixture.ts.net/voice";
    http.expect_turn = true;
    assert(app_link_ask(silence, 4000, audio, 16, &samples, text, sizeof(text)) == ESP_OK);
    assert(http.opens == 1 && http.sent == 2000 && !strcmp(text, "Wok"));
    app_link_set_turn(NULL);
    setup('W');
    action("resume", APP_LINK_ERR_NO_TURN);
    assert(!http.opens);

    // A staged ticket must never follow other user actions or background polls.
    app_link_set_turn(turn_ticket);
    const char *verbs[] = {"next", "allow", "deny", "poll"};
    for (unsigned i = 0; i < sizeof(verbs) / sizeof(verbs[0]); ++i) {
        setup('R');
        action(verbs[i], ESP_OK);
    }
    setup_usage();
    finish_poll("usage", ESP_OK);
    setup_team();
    finish_poll("center", ESP_OK);
    setup('R');
    check(LIMIT, ESP_OK);
    setup_brief('R');
    brief(ESP_OK);

    setup_pause();
    assert(app_link_pause() == ESP_OK && http.opens == 1 && !http.writes);
    expect_locked();
    session_token_char = "d";
    unlock();
    setup('R');
    action("resume", APP_LINK_ERR_NO_TURN);
    assert(!http.opens);
    for (const char *p = "WARMQX"; *p; ++p) {
        setup(*p);
        http.expect_turn = true;
        app_link_set_turn(turn_ticket);
        action("resume", *p == 'X' ? ESP_ERR_INVALID_RESPONSE : ESP_OK);
        assert(http.opens == 1 && http.sent == 6);
        if (*p != 'X') assert(text[0] == *p);
        app_link_set_turn(NULL);
    }

    setup_center(true);
    http.header_eagains = 1;
    finish_poll("center", ESP_OK);
    assert(http.headers == 2);
    setup_center(true);
    http.status = 401;
    finish_poll("center", APP_LINK_ERR_UNAUTHORIZED);
    const int statuses[][2] = {
        {409, APP_LINK_ERR_NO_TURN}, {404, APP_LINK_ERR_LEGACY},
        {401, APP_LINK_ERR_UNAUTHORIZED}, {403, APP_LINK_ERR_UNAUTHORIZED},
    };
    for (unsigned i = 0; i < sizeof(statuses) / sizeof(statuses[0]); ++i) {
        unlock();
        app_link_set_turn(turn_ticket);
        setup('R');
        http.status = statuses[i][0];
        http.expect_turn = true;
        action("resume", statuses[i][1]);
        assert(app_link_last_turn().http == http.status && http.opens == 1);
        app_link_set_turn(NULL);
        if (statuses[i][1] == APP_LINK_ERR_UNAUTHORIZED) expect_locked();
        else {
            setup('R');
            action("poll", ESP_OK);  // A missing turn does not revoke the new PIN session.
        }
        unlock();
        app_link_set_turn(turn_ticket);
        setup_pause();
        http.status = statuses[i][0];
        assert(app_link_pause() == statuses[i][1] && http.opens == 1 && !http.writes);
        expect_locked();
    }
    unlock();
    app_link_set_turn(turn_ticket);
    setup('R');
    http.expect_turn = true;
    http.status = 400;
    action("resume", APP_LINK_ERR_LEGACY);
    setup('R');
    http.expect_turn = true;
    http.header_eagains = 1;
    action("resume", ESP_ERR_TIMEOUT);
    assert(http.opens == 1 && http.headers == 1);
    setup('R');
    http.status = 409;
    action("poll", APP_LINK_ERR_PIN_STATE);
    expect_locked();

    const char *invalid[] = {NULL, "", "1234", "0123456789abcdefabcdef01234567890",
                             "0123456789abcdefabcdef012345678A", "0123456789abcdefabcdef01234567\r\n"};
    for (unsigned i = 0; i < sizeof(invalid) / sizeof(invalid[0]); ++i) {
        unlock();
        app_link_set_turn(turn_ticket);
        app_link_set_turn(invalid[i]);
        setup('W');
        action("resume", APP_LINK_ERR_NO_TURN);
        assert(!http.opens && app_link_pause() == APP_LINK_ERR_NO_TURN && !http.opens);
        expect_locked();
    }
    unlock();
    app_link_set_turn(turn_ticket);
    setup_pause();
    http.offline = true;
    assert(app_link_pause() == APP_LINK_ERR_OFFLINE && !http.opens);
    expect_locked();
    unlock();
    app_link_set_turn(turn_ticket);
    setup_pause();
    host = "unconfigured.invalid";
    assert(app_link_pause() == APP_LINK_ERR_UNCONFIGURED && !http.opens);
    host = "fixture.ts.net";
    expect_locked();
    unlock();
    app_link_set_turn(turn_ticket);
    setup_pause();
    http.fail_turn_header = true;
    assert(app_link_pause() == ESP_ERR_NO_MEM && !http.opens);
    expect_locked();
    unlock();
    app_link_set_turn(turn_ticket);
    setup_pause();
    http.reply[0] = 'x';
    assert(app_link_pause() == ESP_ERR_INVALID_RESPONSE && http.opens == 1);
    expect_locked();
    unlock();
    app_link_set_turn(turn_ticket);
    setup_pause();
    http.url = "https://fixture.ts.net/lock";
    http.expect_turn = false;
    assert(app_link_lock() == ESP_OK && http.opens == 1);
    expect_locked();
}

int main(void)
{
    static const photo_route_t ocr = {"https://fixture.ts.net/vision", app_link_vision};
    static const photo_route_t analysis = {"https://fixture.ts.net/analyze", app_link_analyze};
    check_photo_route(&ocr);
    check_photo_route(&analysis);

    // Native voice must retain its own controls and ADPCM upload.
    setup('A');
    http.url = "https://fixture.ts.net/voice";
    int16_t silence[4000] = {0};
    assert(app_link_ask(silence, 4000, audio, 16, &samples, text, sizeof(text)) == ESP_OK);
    assert(!strcmp(text, "Aok"));
    setup('Q');
    http.url = "https://fixture.ts.net/action";
    http.action = "next";
    assert(app_link_action("next", audio, 16, &samples, text, sizeof(text)) == ESP_OK);
    assert(app_link_last_turn().stage == APP_LINK_RECEIVE && app_link_last_turn().http == 200);
    assert(!strcmp(text, "Qok"));
    check_team_wire();
    check_bridge_frames();
    check_polls();
    check_briefs();
    check_turns();
    assert(worker.attempts == 3 && worker.queued == worker.completed && !worker.queue->full);
    app_link_forget();
    puts("Link OK: photos, voice, action, ticketed pause/resume, AIC3 tasks and quotas, local receipt, shared PSRAM worker, startup retry, queue full, team and usage sessions, read-only brief");
}
