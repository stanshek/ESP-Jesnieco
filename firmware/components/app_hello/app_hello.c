// SPDX-License-Identifier: Apache-2.0
// Modified for the Jesnieco source distribution. See the repository NOTICE.

#include "app_hello.h"
#include "ambient.h"

#include <pthread.h>
#include <stdatomic.h>
#include <time.h>
#include "pet_motion.h"
#include "pet_frames.h"
#include "usage_view.h"
#include "quota_view.h"
#include "team_state.h"
#include "team_view.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define GSP_BUNDLE_ENABLE_RAW_IDS 1
#include "bundle_gsp.h"
#include "approval_glyphs.h"

enum {
    TICK_MS = 20,
    SENSOR_STALE_MS = 1000,
    CAMERA_GUARD_MS = 400, CAMERA_WIDTH = 240, CAMERA_HEIGHT = 320,
    CAMERA_BYTES = CAMERA_WIDTH * CAMERA_HEIGHT * sizeof(uint16_t),
    FRAME_COUNT = 4,
    ROW_COUNT = 7,
    ROW_COLUMNS = 16,        /* 16 x 24 px + a spare em for punctuation. */
    MAX_REPLY_BYTES = 1024,
    PIN_DIGITS = 6,
    TOUCH_SLOP_PX = 3, HEADER_PX = 76,
    USAGE_POLL_MS = 4000, USAGE_RETRY_MS = 30000, USAGE_REFRESH_MS = 60000,
    ENTRY_TIMEOUT_TICKS = 60000 / TICK_MS,
    PAGE_TICKS = 400 / TICK_MS,
    ACCEPT_TICKS = 800 / TICK_MS,
    ROW_BYTES = (ROW_COLUMNS + 1) * 4 + 1,
};

typedef struct {
    const char *id;
    const char *link;
    const char *title;
    const char *hint;
    bool online;
    bool animate;
    bool show_text;
} view_t;

static const view_t views[] = {
    {"wifi",   "连接中", "正在连接 Wi-Fi", "Bridge · Jesnieco", false, false, false},
    {"setup",  "待配置", "请先完成设置", "请前往 Vibe Mode 设置共享信息", false, false, true},
    {"check",  "检查中", "正在检查连接", "Bridge · Jesnieco", false, true, false},
    {"ready",  "已连接", "按住 AI 键说话", "Bridge · Jesnieco", true, false, false},
    {"record", "已连接", "正在听 · 松开发送", "松开发送", true, true, false},
    {"think",  "已连接", "正在思考", "Bridge · Jesnieco", true, true, false},
    {"preview","已连接", " ", " ", true, false, false},
    {"review", "已连接", " ", " ", true, false, false},
    {"reading","已连接", "正在分析图片", " ", true, true, false},
    {"speak",  "已连接", "正在朗读", "按 AI 键停止", true, true, true},
    {"reply",  "已连接", "按住 AI 键说话", "按住 AI 键继续", true, false, true},
    {"more",   "已连接", "按住 AI 键说话", "按住 AI 键继续", true, false, true},
    {"approve", "确认", " ", " ", false, false, true},
    {"error",  "需重试", "遇到问题", "稍后返回主页", false, false, true},
};

typedef struct {
    const view_t *view;
    char text[MAX_REPLY_BYTES + 1];
    bool too_long;
} update_t;

typedef enum {
    OPEN, BOOT, ENTER, CREATE, REPEAT, MISMATCH, WRONG, WAIT, BUSY, BLOCKED, LOCKING,
} pin_mode_t;

typedef struct {
    pin_mode_t mode;
    unsigned entered;
    unsigned seconds;
} pin_screen_t;

typedef enum { NO_CONTACT, TRACKING, SWIPE_LEFT, SWIPE_RIGHT, VERTICAL_STROKE } gesture_t;
typedef enum { PANEL_HOME, PANEL_USAGE, PANEL_QUOTA, PANEL_TEAM, PANEL_COUNT } panel_t;

struct app_hello {
    esp_gsp_handle_t ui;
    void *timer;
    pthread_mutex_t lock;
    /* Worker mailbox. Only these fields are accessed by multiple tasks. */
    update_t pending;
    pin_screen_t pin;
    void (*pin_feedback)(void);
    char digits[PIN_DIGITS + 1];
    char first[PIN_DIGITS + 1];
    bool submitted, pin_dirty, lock_requested, more;
    app_hello_camera_action_t camera;
    bool camera_on, camera_busy, camera_reset, previewing;
    atomic_bool camera_abort;
    atomic_int camera_error;
    uint16_t *camera_pending;
    atomic_bool lock_deferred;
    uint32_t entry_ms, review_ms;
    int decision;
    /* Only GSP changes panel, under lock for worker reads. */
    panel_t panel;
    _Atomic(panel_t) visible_panel;
    bool usage_dirty;
    uint32_t sequence, ticket, usage_at, usage_delay;
    app_hello_usage_state_t usage_state;
    app_usage_t usage_pending;
    team_state_t team;
    uint32_t down_generation;
    app_hello_environment_t environment;
    app_hello_lights_t lights;
    uint32_t sampled_at;
    bool fresh_sample;
    /* GSP dispatch owns everything below, including page and animation. */
    update_t current;
    unsigned frame, page, pages, dwell, beat;
    pet_motion_t pet;
    ambient_t ambient;
    bool nap_visible, shade_visible, heart_visible, screen_input;
    struct pet_decode *decode;
    uint32_t pet_key;
    uint16_t pet_bind, resume_bind;
    int pet_dx;
    bool finger_down, team_banner, team_unread;
    uint32_t banner_revision;
    gesture_t gesture;
    int swipe_x, swipe_y, last_x, last_y;
    app_usage_t usage_display;
    /* Persistent scratch avoids a multi-kilobyte dispatch stack frame. */
    app_team_t center_display;
    app_hello_usage_state_t displayed_usage;
    bool valid, answered, camera_visible, entry_visible;
    bool camera_bound, live_visible, frozen_visible, waiting_visible;
    uint32_t camera_at;
    char rows[ROW_COUNT][ROW_BYTES];
    app_hello_snapshot_t diagnostics;
};

static esp_gsp_err_t (*const wave[FRAME_COUNT])(esp_gsp_handle_t, bool) = {
    gsp_hello_wave_0_set_visible, gsp_hello_wave_1_set_visible,
    gsp_hello_wave_2_set_visible, gsp_hello_wave_3_set_visible,
};

static esp_gsp_err_t (*const row[ROW_COUNT])(esp_gsp_handle_t, const char *) = {
    gsp_hello_row_0_set_text, gsp_hello_row_1_set_text, gsp_hello_row_2_set_text,
    gsp_hello_row_3_set_text, gsp_hello_row_4_set_text, gsp_hello_row_5_set_text,
    gsp_hello_row_6_set_text,
};

static void remember(struct app_hello *app, esp_gsp_err_t err)
{
    if (err != ESP_GSP_OK) {
        app->diagnostics.last_error = err;
        app->valid = false;
    }
}

/* Empty input and incomplete trailing code points never reach the shaper. */
static size_t utf8_span(const unsigned char *s)
{
    if (*s < 0x80) {
        return *s != 0;
    }
    if (*s < 0xc2 || *s > 0xf4) {
        return 0;
    }
    const size_t length = *s < 0xe0 ? 2 : *s < 0xf0 ? 3 : 4;
    for (size_t i = 1; i < length; ++i) {
        if ((s[i] & 0xc0) != 0x80) {
            return 0;
        }
    }
    if ((*s == 0xe0 && s[1] < 0xa0) || (*s == 0xed && s[1] >= 0xa0) ||
        (*s == 0xf0 && s[1] < 0x90) || (*s == 0xf4 && s[1] >= 0x90)) {
        return 0;
    }
    return length;
}

static bool closing_mark(const char *s, size_t length)
{
    if (length == 1) {
        return strchr(",.?!;:)]", *s) != NULL;
    }
    if (length != 3) {
        return false;
    }
    static const char marks[] = "。，！？：；、）》】」”’";
    for (size_t i = 0; i < sizeof(marks) - 1; i += 3) {
        if (memcmp(marks + i, s, 3) == 0) {
            return true;
        }
    }
    return false;
}

static void wipe(void *address, size_t size)
{
    volatile unsigned char *p = address;
    while (size--) {
        *p++ = 0;
    }
}

static bool is_view(const struct app_hello *app, const char *id)
{
    return app->current.view && strcmp(app->current.view->id, id) == 0;
}

static bool supported(const unsigned char *s, size_t n)
{
    if (n == 1) {
        return *s == '\n' || (*s >= 32 && *s < 127);
    }
    if (n > 3) {
        return false;
    }
    unsigned cp = *s & (n == 2 ? 31 : 15);
    for (size_t i = 1; i < n; ++i) {
        cp = (cp << 6) | (s[i] & 63);
    }
    return (approval_glyphs[cp / 32] & (1u << (cp % 32))) != 0;
}

/* Reflow at most 1024 bytes. Keep only the selected seven rows in memory.
 * Review mode keeps line breaks and never drops repeated spaces. */
static unsigned layout_text(struct app_hello *app, const char *text)
{
    const bool approval = is_view(app, "approve");
    bool nonblank = false;
    unsigned line = 0, column = 0;
    size_t used = 0;
    memset(app->rows, 0, sizeof(app->rows));
    while (*text) {
        const size_t n = utf8_span((const unsigned char *)text);
        if (!n) {
            app->valid = false;
            break;
        }
        if (approval && !supported((const unsigned char *)text, n)) {
            app->valid = false;
        }
        if (*text == '\n') {
            ++text;
            ++line;
            column = used = 0;
            continue;
        }
        if (column >= ROW_COLUMNS && (column > ROW_COLUMNS || !closing_mark(text, n))) {
            ++line;
            column = used = 0;
        }
        const bool space = n == 1 && (unsigned char)*text <= ' ';
        if (!space) {
            nonblank = true;
        }
        if (line / ROW_COUNT == app->page) {
            char *line_text = app->rows[line % ROW_COUNT];
            if (space) {
                line_text[used++] = ' ';
            } else {
                memcpy(line_text + used, text, n);
                used += n;
            }
        }
        ++column;
        text += n;
    }
    const unsigned lines = line + (column > 0);
    app->pages = lines ? (lines + ROW_COUNT - 1) / ROW_COUNT : 1;
    if (approval && (!nonblank || app->pages > 99)) {
        app->valid = false;
    }
    unsigned start = app->page * ROW_COUNT;
    return lines <= start ? 0 : lines - start > ROW_COUNT ? ROW_COUNT : lines - start;
}

/* The image decoder can outlive a controller. Its completion callback references
 * only this small ref-counted ticket, never a display, frame or UI controller. */
struct pet_decode {
    atomic_uint refs;
    atomic_int result;
    atomic_bool busy;
};

static uint32_t pet_now(void)
{
    struct timespec t = {0};
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (uint32_t)t.tv_sec * 1000U + (uint32_t)(t.tv_nsec / 1000000);
}

static void drop_decode(struct pet_decode *ticket)
{
    if (ticket && atomic_fetch_sub(&ticket->refs, 1) == 1) free(ticket);
}

static void frame_released(void *ctx)
{
    (void)ctx;  /* The QOI bank is read-only and lives for the entire process. */
}

static void frame_done(esp_gsp_handle_t ui, uint16_t bind, gsp_err_t status, void *ctx)
{
    (void)ui;
    (void)bind;
    struct pet_decode *ticket = ctx;
    atomic_store(&ticket->result, (int)status);
    atomic_store(&ticket->busy, false);
    drop_decode(ticket);
}

static void paint_pet(struct app_hello *app, uint32_t now)
{
    if ((app->nap_visible || app->camera_visible) && is_view(app, "ready")) return;
    if (!app->pet_bind || !app->decode || !app->pet.enabled || app->lock_deferred) return;
    struct pet_decode *ticket = app->decode;
    if (atomic_load(&ticket->busy)) return;
    int status = atomic_exchange(&ticket->result, 0);
    if (status) {
        app->diagnostics.last_error = ESP_GSP_ERR_INVALID_STATE;
        app->pet_key = 0;
    }
    pet_pose_t pose = pet_pose(&app->pet, now);
    if (app->pet_bind == GSP_HELLO_BIND_PET && pose.dx != app->pet_dx) {
        esp_gsp_err_t e = esp_gsp_component_set_position(app->ui, GSP_HELLO_OBJ_KEY_PET,
                                                          30 + pose.dx / 2, 55);
        if (e == ESP_GSP_OK) app->pet_dx = pose.dx;
        else app->diagnostics.last_error = e;
    }
    const void *bytes = NULL;
    size_t size = 0;
    uint32_t key = 0;
    pet_frame_get(pose.row, pose.frame, &bytes, &size, &key);
    if (!bytes || key == app->pet_key) return;
    esp_gsp_image_options_t options = {
        .ownership = ESP_GSP_IMAGE_BORROW, .on_release = frame_released,
        .cache_key = key, .on_complete = frame_done, .complete_ctx = ticket,
    };
    atomic_fetch_add(&ticket->refs, 1);
    atomic_store(&ticket->busy, true);
    esp_gsp_err_t err = esp_gsp_set_image_ex(app->ui, app->pet_bind, bytes, size, &options);
    if (err == ESP_GSP_OK) {
        app->pet_key = key;
    } else {
        atomic_store(&ticket->busy, false);
        drop_decode(ticket);
        app->diagnostics.last_error = err;
    }
}

static void set_companion(struct app_hello *app, uint16_t bind);
static void render(struct app_hello *app);

static bool can_swipe(const struct app_hello *app)
{
    return !app->answered && (is_view(app, "ready") || is_view(app, "reply") || is_view(app, "more"));
}

/* The 45-second reply timeout replaces the page behind the dashboard.
 * Voice, review and PIN updates still take priority over the dashboard. */
static bool background_reset(const struct app_hello *app)
{
    return app->panel != PANEL_HOME && app->pending.view && !strcmp(app->pending.view->id, "ready");
}

/* Only the dispatch thread calls this, holding the mailbox lock. */
static void change_page(struct app_hello *app, panel_t next)
{
    app->panel = next;
    if (next == PANEL_TEAM || next == PANEL_QUOTA) {
        app->team.dirty = true;
        if (pet_now() - app->team.checked_at >= 12000 || app->team.state == APP_HELLO_LOADING)
            app->team.delay = 0;
    }
    app->team.cursor = (team_cursor_t){0};
    app->team.quota_page = 0;
    app->gesture = NO_CONTACT;
    app->usage_dirty = false;
    app->ticket = app->usage_delay = 0;
    wipe(&app->usage_pending, sizeof(app->usage_pending));
}

static void draw_usage(struct app_hello *app, app_hello_usage_state_t state, const app_usage_t *data)
{
    /* The authored initial view is already loading. Do not clear 35 fields
     * again on a pending poll or a quick round trip before any data arrived. */
    if (!data && state == app->displayed_usage) return;
    esp_gsp_err_t result = usage_view(app->ui, state, data);
    remember(app, result);
    app->displayed_usage = result == ESP_GSP_OK ? state : APP_HELLO_EXPIRED;
}

/* Exchange only the outgoing and incoming siblings. Keep the others hidden.
 * If GSP rejects the transaction, retry with the same visible panel. */
static void sync_layers(struct app_hello *app)
{
    static const gsp_component_key_t keys[PANEL_COUNT] = {
        [PANEL_HOME] = GSP_HELLO_OBJ_KEY_HERMES,
        [PANEL_USAGE] = GSP_HELLO_OBJ_KEY_USAGE,
        [PANEL_TEAM] = GSP_HELLO_OBJ_KEY_TEAM,
        [PANEL_QUOTA] = GSP_HELLO_OBJ_KEY_QUOTA,
    };
    const panel_t old = app->visible_panel;
    if (old == app->panel) return;
#ifdef JESNIECO_SIM_BRIDGE
    /* PC bridge 1.5.1 only exports individual visibility commands. */
    esp_gsp_err_t err = esp_gsp_component_set_visible(app->ui, keys[old], false);
    if (err == ESP_GSP_OK) {
        err = esp_gsp_component_set_visible(app->ui, keys[app->panel], true);
        if (err != ESP_GSP_OK) remember(app, esp_gsp_component_set_visible(app->ui, keys[old], true));
    }
#else
    const gsp_component_update_t pages[] = {
        {keys[old], GSP_COMPONENT_PROP_VISIBLE, {.type = GSP_VALUE_BOOL, .data.boolean = false}},
        {keys[app->panel], GSP_COMPONENT_PROP_VISIBLE, {.type = GSP_VALUE_BOOL, .data.boolean = true}},
    };
    esp_gsp_err_t err = esp_gsp_component_set_many(app->ui, pages, 2);
#endif
    if (err != ESP_GSP_OK) {
        remember(app, err);
        return;
    }
    app->visible_panel = app->panel;
    if (old == PANEL_TEAM) remember(app, team_view(app->ui, APP_HELLO_LOADING, NULL, NULL));
    if (old == PANEL_QUOTA) remember(app, quota_view(app->ui, APP_HELLO_LOADING, NULL, 0));
    if (old == PANEL_USAGE) draw_usage(app, APP_HELLO_LOADING, NULL);
}

static void show_dashboard(struct app_hello *app)
{
    if (app->visible_panel == PANEL_HOME) {
        app->resume_bind = app->pet_bind;
        set_companion(app, 0);
    } else if (app->panel == PANEL_HOME) {
        /* Preserve the answer across any number of dashboard-to-dashboard swipes. */
        if (app->resume_bind) set_companion(app, app->resume_bind);
        else render(app);
    }
    sync_layers(app);
    ++app->diagnostics.count;
}

/* The first clear axis owns the contact through release, even on reversal. */
static void track_gesture(struct app_hello *app, int x, int y, bool pressed)
{
    /* Some drivers signal release with (0,0) or invalid coordinates. */
    if (pressed || ((x || y) && x >= 0 && y >= 0 && x < 480 && y < 480)) {
        app->last_x = x < 0 ? 0 : x > 479 ? 479 : x;
        app->last_y = y < 0 ? 0 : y > 479 ? 479 : y;
    }
    if (app->gesture != TRACKING) return;
    int dx = abs(app->last_x - app->swipe_x);
    int dy = abs(app->last_y - app->swipe_y);
    if (dx >= TOUCH_SLOP_PX && dx > dy) {
        app->gesture = app->last_x < app->swipe_x ? SWIPE_LEFT : SWIPE_RIGHT;
        pet_cancel_touch(&app->pet);
    } else if (dy >= PET_STROKE_PX && dy >= dx) {
        app->gesture = VERTICAL_STROKE;
    }
}

static void pet_pointer(esp_gsp_handle_t ui, int32_t x, int32_t y, bool pressed, void *ctx)
{
    (void)ui;
    struct app_hello *app = ctx;
    bool down = pressed && !app->finger_down;
    app->finger_down = pressed;
    if (app->lock_deferred || !can_swipe(app) || pthread_mutex_trylock(&app->lock) != 0) {
        app->gesture = NO_CONTACT;
        pet_cancel_touch(&app->pet);
        return;
    }
    bool allow = app->pin.mode == OPEN && !app->pin_dirty && !app->pending.view &&
                 app->visible_panel == app->panel &&
                 !app->camera_visible && !app->camera_on;
    if (allow && down) app->screen_input = true;
    if (down) {
        bool controls = app->panel == PANEL_HOME && (app->pages > 1 || is_view(app, "more")) && y >= 391;
        bool stage = !controls && y >= HEADER_PX && y < 480 && x >= 0 && x < 480;
        app->gesture = stage ? TRACKING : NO_CONTACT;
        app->down_generation = app->team.generation;
        app->swipe_x = x;
        app->swipe_y = y;
    }
    if (!allow) {
        app->gesture = NO_CONTACT;
        pet_cancel_touch(&app->pet);
    }
    if (app->gesture != NO_CONTACT) track_gesture(app, x, y, pressed);
    gesture_t gesture = app->gesture;
    bool changed = !pressed && (gesture == SWIPE_LEFT || gesture == SWIPE_RIGHT);
    if (changed) {
        unsigned step = gesture == SWIPE_LEFT ? 1 : PANEL_COUNT - 1;
        change_page(app, (panel_t)((app->panel + step) % PANEL_COUNT));
    } else if (!pressed && app->team.state == APP_HELLO_LOADED && !app->team.dirty &&
               app->down_generation == app->team.generation) {
        team_state_t *s = &app->team;
        int dy = app->last_y - app->swipe_y;
        if (app->panel == PANEL_TEAM) {
            if (gesture == TRACKING)
                s->dirty = team_cursor_tap(&s->cursor, &s->data, app->swipe_x, app->swipe_y,
                                           app->last_x, app->last_y);
            else if (gesture == VERTICAL_STROKE)
                s->dirty = team_cursor_scroll(&s->cursor, &s->data, dy);
        } else if (app->panel == PANEL_QUOTA && gesture == VERTICAL_STROKE) {
            unsigned next = dy < 0 && s->data.quota_count > QUOTA_PAGE_SIZE ? 1 : 0;
            s->dirty = s->quota_page != next;
            s->quota_page = next;
        }
    }
    if (!pressed) app->gesture = NO_CONTACT;
    pthread_mutex_unlock(&app->lock);
    if (changed) show_dashboard(app);
    else if ((gesture == TRACKING || gesture == VERTICAL_STROKE) &&
             app->panel == PANEL_HOME && is_view(app, "ready")) {
        pet_touch(&app->pet, app->last_x, app->last_y, pressed, pet_now());
    }
}

static void set_companion(struct app_hello *app, uint16_t bind)
{
    if (app->pet_bind != bind) {
        app->pet_key = 0;
        app->gesture = NO_CONTACT;
        app->pet_bind = bind;
    }
    uint32_t now = pet_now();
    int row = !bind ? -1 : is_view(app, "ready") ? 0 :
        (is_view(app, "error") || is_view(app, "wifi")) ? 5 :
        is_view(app, "record") ? 6 :
        (is_view(app, "think") || is_view(app, "reading")) ? 7 :
        is_view(app, "speak") ? 3 : 8;
    pet_mode(&app->pet, row, now);
    paint_pet(app, now);
}

static void render(struct app_hello *app)
{
    const view_t *view = app->current.view;
    const esp_gsp_handle_t ui = app->ui;
    const bool approval = is_view(app, "approve");
    const unsigned lines = layout_text(app, view->show_text ? app->current.text : "");
    const bool show_wave = !approval && !lines && !is_view(app,"preview") && !is_view(app,"review");
    const bool portrait = !approval && lines && lines <= 3 && app->pages == 1;
    const bool mini = !approval && lines && !portrait;
    const unsigned first_line = portrait ? 4 + (3 - lines) / 2 : (ROW_COUNT - lines) / 2;
    remember(app, gsp_hello_stage_set_visible(ui,show_wave));
    remember(app, gsp_hello_home_page_set_visible(ui, can_swipe(app)));
    remember(app, gsp_hello_portrait_set_visible(ui,portrait));
    remember(app, gsp_hello_mini_set_visible(ui,mini));
    set_companion(app, show_wave ? GSP_HELLO_BIND_PET : portrait ? GSP_HELLO_BIND_PET_REPLY :
                       mini ? GSP_HELLO_BIND_PET_BADGE : 0);
    const bool paged = app->pages > 1;
    const bool further = is_view(app, "more") && app->page + 1 == app->pages;
    char label[32];
    snprintf(label, sizeof(label), "%s%u/%u", approval ? "确认 " : "回复 ", app->page + 1, app->pages);

    remember(app, gsp_hello_permit_set_visible(ui, false));
    remember(app, gsp_hello_link_set_text(ui, paged || approval ? label : view->link));
    remember(app, gsp_hello_online_set_visible(ui, view->online));
    remember(app, gsp_hello_title_set_text(ui, show_wave ? view->title : " "));
    remember(app, gsp_hello_hint_set_text(ui, show_wave || approval || paged || further ? " " : view->hint));
    remember(app, wave[app->frame](ui, false));
    app->frame = 0;
    if (show_wave) {
        remember(app, wave[0](ui, true));
    }
    for (unsigned i = 0; i < ROW_COUNT; ++i) {
        const char *value = (!(portrait && lines == 1) && i >= first_line && i < first_line + lines)
                            ? app->rows[i - first_line] : " ";
        remember(app, row[i](ui, *value ? value : " "));
    }
    remember(app, gsp_hello_single_set_text(ui, portrait && lines == 1 ? app->rows[0] : " "));
    remember(app, gsp_hello_nav_set_visible(ui, paged));
    remember(app, gsp_hello_review_set_visible(ui, approval));
    remember(app, gsp_hello_continuation_set_visible(ui, paged && !approval && !further));
    remember(app, gsp_hello_continue_hint_set_text(ui, is_view(app, "speak") ? "按 AI 键停止" : "按住 AI 键继续"));
    remember(app, gsp_hello_further_set_visible(ui, further && !app->answered));
    remember(app, gsp_hello_home_set_visible(ui, true));
    remember(app, gsp_hello_pin_view_set_visible(ui, false));
    if (approval) {
        app->review_ms = pet_now();
        app->dwell = app->page + 1 == app->pages ? ACCEPT_TICKS : PAGE_TICKS;
        remember(app, gsp_hello_reason_set_text(ui, app->answered ? "已提交" :
                                              !app->valid ? "不可用" : app->page + 1 == app->pages ? "请稍候" : "请读完"));
    }
    app->diagnostics.celebrating = view->animate && show_wave;
    ++app->diagnostics.count;
}

static void render_pin(struct app_hello *app, pin_screen_t pin)
{
    static esp_gsp_err_t (*const dot[PIN_DIGITS])(esp_gsp_handle_t, bool) = {
        gsp_hello_dot_0_set_visible, gsp_hello_dot_1_set_visible, gsp_hello_dot_2_set_visible,
        gsp_hello_dot_3_set_visible, gsp_hello_dot_4_set_visible, gsp_hello_dot_5_set_visible,
    };
    const esp_gsp_handle_t ui = app->ui;
    remember(app, gsp_hello_home_set_visible(ui, false));
    set_companion(app,0);
    remember(app, gsp_hello_pin_view_set_visible(ui, true));
    if (app->current.view) {
        remember(app, gsp_hello_single_set_text(ui, " "));
        for (unsigned i = 0; i < ROW_COUNT; ++i) {
            remember(app, row[i](ui, " "));
        }
        wipe(&app->current, sizeof(app->current));
        wipe(app->rows, sizeof(app->rows));
    }
    char delay[48];
    const char *title;
    switch (pin.mode) {
    case ENTER: title = "请输入六位密码"; break;
    case CREATE: title = "首次设置六位密码"; break;
    case REPEAT: title = "请再次输入密码"; break;
    case MISMATCH: title = "密码不一致，请重新设置"; break;
    case WRONG: title = "密码错误，请重试"; break;
    case WAIT:
        snprintf(delay, sizeof(delay), "%u 秒后再试", pin.seconds);
        title = delay;
        break;
    case BUSY: title = "正在验证"; break;
    case LOCKING: title = "正在锁屏"; break;
    case BLOCKED: title = "暂时无法解锁"; break;
    default: title = "正在启动"; break;
    }
    bool allow = pin.mode >= ENTER && pin.mode <= WRONG;
    remember(app, gsp_hello_pin_title_set_text(ui, title));
    remember(app, gsp_hello_keys_set_visible(ui, allow));
    remember(app, gsp_hello_hold_set_visible(ui, !allow && pin.mode != BLOCKED));
    remember(app, gsp_hello_blocked_set_visible(ui, pin.mode == BLOCKED));
    if (pin.mode == BLOCKED) {
        static esp_gsp_err_t (*const message[ROW_COUNT])(esp_gsp_handle_t, const char *) = {
            gsp_hello_blocked_0_set_text, gsp_hello_blocked_1_set_text, gsp_hello_blocked_2_set_text,
            gsp_hello_blocked_3_set_text, gsp_hello_blocked_4_set_text, gsp_hello_blocked_5_set_text,
            gsp_hello_blocked_6_set_text,
        };
        app->page = 0;
        unsigned n = layout_text(app, app->current.text[0] ? app->current.text : "请重新启动设备");
        unsigned first = (ROW_COUNT - n) / 2;
        for (unsigned i = 0; i < ROW_COUNT; ++i) {
            const char *value = i >= first && i < first + n ? app->rows[i - first] : " ";
            remember(app, message[i](ui, *value ? value : " "));
        }
    }
    for (unsigned i = 0; i < PIN_DIGITS; ++i) {
        remember(app, dot[i](ui, i < pin.entered));
    }
    app->diagnostics.celebrating = false;
    ++app->diagnostics.count;
}

/* Canvas owns an accepted frame until release. The callback can run inline
 * or after controller shutdown, so it holds only a private pixel allocation. */
static void release_preview(void *pixels)
{
    if (!pixels) return;
    wipe(pixels, CAMERA_BYTES);
    free(pixels);
}

static void reset_preview(struct app_hello *app)
{
    release_preview(app->camera_pending);
    app->camera_pending = NULL;
    app->camera_reset = true;
}

static void close_preview(struct app_hello *app)
{
    app->camera = APP_HELLO_CAMERA_IDLE;
    app->camera_on = app->camera_busy = app->previewing = false;
    reset_preview(app);
}

/* Called with the mailbox locked. Locking revokes every pending one-shot. */
static void set_pin(struct app_hello *app, pin_mode_t mode)
{
    close_preview(app);
    team_reset(&app->team, pet_now());
    app->lights = (app_hello_lights_t){0};
    app->environment.present = app->fresh_sample = false;
    wipe(app->first, sizeof(app->first));
    wipe(app->digits, sizeof(app->digits));
    wipe(&app->pending, sizeof(app->pending));
    app->pin = (pin_screen_t){.mode = mode};
    app->entry_ms = 0;
    app->pin_dirty = true;
    app->submitted = false;
    app->more = false;
    app->decision = 0;
}

static void take_update(struct app_hello *app)
{
    if (pthread_mutex_trylock(&app->lock) != 0) {
        return;
    }
    if (app->lock_deferred) {
        app->lock_deferred = false;
        if (app->pin.mode == OPEN) {
            set_pin(app, LOCKING);
            app->lock_requested = true;
        }
    }
    if (app->pin_dirty) {
        app->entry_ms = pet_now();
    } else if (app->pin.mode == REPEAT || (app->pin.entered && !app->submitted && app->pin.mode != BUSY)) {
        if (pet_now() - app->entry_ms >= ENTRY_TIMEOUT_TICKS * TICK_MS) {
            set_pin(app, app->pin.mode == ENTER ? ENTER : CREATE);
        }
    }
    const pin_screen_t pin = app->pin;
    const bool show_pin = app->pin_dirty && pin.mode != OPEN;
    const bool status = pin.mode == OPEN && app->pending.view;
    const bool reset = status && background_reset(app);
    const bool leave = app->panel != PANEL_HOME && (show_pin || (status && !reset));
    if (leave) change_page(app, PANEL_HOME);
    bool update_usage = app->panel == PANEL_USAGE && app->usage_dirty;
    bool quota = app->panel == PANEL_QUOTA;
    bool update_team = (quota || app->panel == PANEL_TEAM) && (app->team.dirty || reset);
    team_cursor_t cursor = {0};
    unsigned quota_page = 0;
    app_hello_usage_state_t center_state = app->team.state;
    if (update_team) {
        cursor = app->team.cursor;
        if (app->team.data.quota_count <= QUOTA_PAGE_SIZE) app->team.quota_page = 0;
        quota_page = app->team.quota_page;
        app->center_display = app->team.data;
        app->team.dirty = false;
    }
    app_hello_usage_state_t state = app->usage_state;
    if (update_usage) {
        app->usage_display = app->usage_pending;
        wipe(&app->usage_pending, sizeof(app->usage_pending));
        app->usage_dirty = false;
    }
    if (status || (show_pin && pin.mode == BLOCKED)) {
        app->current = app->pending;
        wipe(&app->pending, sizeof(app->pending));
    }
    app->pin_dirty = false;
    pthread_mutex_unlock(&app->lock);
    if (leave) {
        sync_layers(app);
    } else if (update_team) {
        const app_team_t *data = center_state == APP_HELLO_LOADED ? &app->center_display : NULL;
        esp_gsp_err_t err = quota ? quota_view(app->ui, center_state, data, quota_page) :
                                  team_view(app->ui, center_state, data, &cursor);
        remember(app, err);
        wipe(&app->center_display, sizeof(app->center_display));
        if (pthread_mutex_lock(&app->lock) == 0) {
            team_state_t *s = &app->team;
            if (err != ESP_GSP_OK) s->dirty = true;
            // A successful detail paint is the only local receipt. Neither opening
            // the list nor a rejected rendering transaction dismisses anything.
            else if (!quota && data && app->pin.mode == OPEN && !app->lock_deferred &&
                     app->visible_panel == PANEL_TEAM && app->panel == PANEL_TEAM &&
                     cursor.detail.type == APP_ITEM_FRESH && cursor.detail.id &&
                     cursor.detail.id == s->cursor.detail.id && s->last_seen != cursor.detail.id &&
                     s->pending_count < APP_TEAM_ITEMS) {
                s->last_seen = cursor.detail.id;
                bool queued = false;
                for (unsigned i = 0; i < s->pending_count; ++i)
                    if (s->pending[i] == cursor.detail.id) queued = true;
                if (!queued) {
                    s->pending[s->pending_count++] = cursor.detail.id;
                    s->delay = 0;
                }
            }
            pthread_mutex_unlock(&app->lock);
        }
        wipe(&cursor, sizeof(cursor));
        ++app->diagnostics.count;
    } else if (update_usage) {
        draw_usage(app, state, state == APP_HELLO_LOADED ? &app->usage_display : NULL);
        wipe(&app->usage_display, sizeof(app->usage_display));
        ++app->diagnostics.count;
    }
    if (show_pin) {
        render_pin(app, pin);
    } else if (status) {
        app->page = 0;
        app->valid = !app->current.too_long;
        app->answered = false;
        app->gesture = NO_CONTACT;
        pet_cancel_touch(&app->pet);
        if (reset) {
            app->pages = 1;
            app->resume_bind = 0;
            wipe(app->rows, sizeof(app->rows));
        } else {
            render(app);
        }
    }
}

/* Non-command channel. Sensor observations never enter the button handler,
 * PIN input, dashboard tickets, voice worker or its session clock. */
void app_hello_environment(app_hello_handle_t app, const app_hello_environment_t *input,
                           app_hello_lights_t *output)
{
    if (!output) return;
    *output = (app_hello_lights_t){0};
    if (!app || !input || pthread_mutex_lock(&app->lock) != 0) return;
    if (app->pin.mode == OPEN && !app->pin_dirty) {
        app->environment = *input;
        app->sampled_at = pet_now();
        app->fresh_sample = true;
        if (input->present) *output = app->lights;
    }
    pthread_mutex_unlock(&app->lock);
}

static ambient_mode_t ambient_mode(const struct app_hello *app)
{
    if (app->pin.mode != OPEN || app->lock_deferred || !app->current.view) return AMBIENT_OFF;
    if (app->panel != PANEL_HOME || app->visible_panel != PANEL_HOME || app->camera_on) return AMBIENT_PANEL;
    if (is_view(app, "ready")) return AMBIENT_HOME;
    if (is_view(app, "record")) return AMBIENT_RECORD;
    if (is_view(app, "think") || is_view(app, "reading")) return AMBIENT_THINK;
    if (is_view(app, "speak")) return AMBIENT_SPEAK;
    if (is_view(app, "approve")) return AMBIENT_REVIEW;
    if (is_view(app, "reply") || is_view(app, "more")) return AMBIENT_REPLY;
    return AMBIENT_ERROR;
}

static void sync_visibility(struct app_hello *app, bool *shown, bool wanted,
                            esp_gsp_err_t (*set)(esp_gsp_handle_t, bool))
{
    if (*shown == wanted) return;
    esp_gsp_err_t err = set(app->ui, wanted);
    if (err == ESP_GSP_OK) *shown = wanted;
    else remember(app, err);
}

/* Only the render thread submits frames. The last live frame stays bound
 * throughout review, even if capture finished before the next render tick. */
static void sync_camera(struct app_hello *app, bool visible, bool reset, uint16_t *pixels)
{
    if (app->camera_bound && (reset || !visible)) {
        esp_gsp_err_t err = esp_gsp_canvas_stop(app->ui, GSP_HELLO_BIND_VIEWFINDER);
        if (err == ESP_GSP_OK) app->camera_bound = false;
        else {
            remember(app, err);
            app->camera_error = err;
            app->camera_abort = true;
            visible = false;
        }
    }
    if (pixels && visible) {
        esp_gsp_err_t err = esp_gsp_canvas_push(app->ui, GSP_HELLO_BIND_VIEWFINDER,
                                               pixels, CAMERA_WIDTH * sizeof(*pixels),
                                               release_preview, pixels);
        if (err == ESP_GSP_OK) {
            app->camera_bound = true;
            pixels = NULL;
        } else {
            /* Never offer upload for a frame the renderer has rejected. */
            remember(app, err);
            app->camera_error = err;
            app->camera_abort = true;
            visible = false;
        }
    }
    release_preview(pixels);
    bool live = visible && app->camera_bound && is_view(app, "preview");
    bool frozen = visible && app->camera_bound && is_view(app, "review");
    if ((live && (reset || !app->live_visible)) || (frozen && !app->frozen_visible)) {
        app->camera_at = pet_now();
    }
    sync_visibility(app, &app->waiting_visible, visible && !app->camera_bound,
                    gsp_hello_camera_wait_set_visible);
    sync_visibility(app, &app->live_visible, live, gsp_hello_camera_live_set_visible);
    sync_visibility(app, &app->frozen_visible, frozen, gsp_hello_camera_review_set_visible);
    sync_visibility(app, &app->camera_visible, visible, gsp_hello_camera_prompt_set_visible);
}

static void sync_ambient(struct app_hello *app)
{
    if (pthread_mutex_trylock(&app->lock) != 0) return;
    uint32_t now = pet_now();
    if (now - app->sampled_at >= SENSOR_STALE_MS) app->environment.present = false;
    bool prompt = app->camera_on && !app->camera_abort && !app->lock_deferred &&
                  (is_view(app, "preview") || is_view(app, "review"));
    bool reset = app->camera_reset;
    app->camera_reset = false;
    uint16_t *pixels = NULL;
    if (!app->pending.view || !app->camera_on || app->camera_abort) {
        pixels = app->camera_pending;
        app->camera_pending = NULL;
    }
    ambient_mode_t mode = ambient_mode(app);
    bool screen = app->screen_input || app->finger_down || app->gesture != NO_CONTACT;
    reaction_t reaction = ambient_step(&app->ambient, mode, &app->environment,
                                       app->fresh_sample, screen, now, &app->lights);
    bool awake = mode == AMBIENT_HOME && !app->ambient.asleep && !app->pending.view;
    /* A failed switch or content update must not consume an unseen alert. */
    if (app->panel == PANEL_TEAM && app->visible_panel == PANEL_TEAM && !app->team.dirty)
        team_read(&app->team);
    bool banner = team_tick(&app->team, awake, now);
    bool unread = awake && app->team.unread;
    char notice[sizeof(app->team.message)];
    uint32_t banner_revision = app->team.revision;
    bool new_banner = banner && (!app->team_banner || banner_revision != app->banner_revision);
    if (new_banner) memcpy(notice, app->team.message, sizeof(notice));
    if ((awake || app->panel == PANEL_TEAM) && app->environment.present &&
        !app->ambient.asleep && app->ambient.effect == NO_REACTION && !app->pending.view &&
        app->pin.mode == OPEN && !app->lock_deferred) {
        team_lights(&app->team, app->ambient.dark, now, &app->lights);
    }
    bool celebrate = new_banner && app->team.alert == APP_TEAM_DONE;
    app->fresh_sample = false;
    app->screen_input = false;
    pthread_mutex_unlock(&app->lock);

    /* Only change the companion layer. Higher priority views stay readable.
     * Retry a rejected GSP setter on the next tick. */
    bool nap = app->ambient.asleep;
    bool dim = mode == AMBIENT_HOME && (app->ambient.dark || nap);
    sync_visibility(app, &app->team_unread, unread, gsp_hello_team_unread_set_visible);
    if (new_banner) {
        esp_gsp_err_t err = gsp_hello_team_notice_set_text(app->ui, notice);
        if (err == ESP_GSP_OK) app->banner_revision = banner_revision;
        else { remember(app, err); banner = false; }
    }
    sync_visibility(app, &app->team_banner, banner, gsp_hello_team_banner_set_visible);
    if (celebrate && !screen && reaction == NO_REACTION) pet_react(&app->pet, true, false, now);
    sync_visibility(app, &app->entry_visible, mode == AMBIENT_HOME && !nap,
                    gsp_hello_camera_entry_set_visible);
    sync_camera(app, prompt, reset, pixels);
    sync_visibility(app, &app->nap_visible, nap, gsp_hello_nap_set_visible);
    sync_visibility(app, &app->shade_visible, dim, gsp_hello_shade_set_visible);
    sync_visibility(app, &app->heart_visible, app->ambient.effect == WAVE_ONCE,
                    gsp_hello_heart_set_visible);
    if (reaction != NO_REACTION) pet_react(&app->pet, reaction == JUMP_ONCE, reaction == GREET, now);
}

static void tick(esp_gsp_handle_t ui, void *ctx)
{
    struct app_hello *app = ctx;
    unsigned before = app->diagnostics.count;
    take_update(app);
    sync_layers(app);
    sync_ambient(app);
    if (before != app->diagnostics.count || app->lock_deferred) {
        return;
    }
    paint_pet(app,pet_now());
    if (is_view(app, "approve") && app->dwell && !app->answered) {
        if (pet_now() - app->review_ms < app->dwell * TICK_MS) return;
        app->dwell = 0;
        if (app->valid && app->page + 1 == app->pages) {
            remember(app, gsp_hello_permit_set_visible(ui, true));
        }
    } else if (app->diagnostics.celebrating && ++app->beat >= 100 / TICK_MS) {
        app->beat = 0;
        remember(app, wave[app->frame](ui, false));
        app->frame = (app->frame + 1) % FRAME_COUNT;
        remember(app, wave[app->frame](ui, true));
    }
}

static bool press_pin(struct app_hello *app, gsp_hello_action_t action)
{
    if (app->pin.mode < ENTER || app->pin.mode > WRONG) {
        return false;
    }
    if (action == GSP_HELLO_ACTION_ERASE_PIN) {
        if (!app->pin.entered) return false;
        app->digits[--app->pin.entered] = 0;
    } else if (action == GSP_HELLO_ACTION_CLEAR_PIN) {
        if (!app->pin.entered) return false;
        wipe(app->digits, sizeof(app->digits));
        app->pin.entered = 0;
    } else if (action >= GSP_HELLO_ACTION_DIGIT_0 && action <= GSP_HELLO_ACTION_DIGIT_9) {
        if (app->pin.mode == MISMATCH) {
            app->pin.mode = CREATE;
        } else if (app->pin.mode == WRONG) {
            app->pin.mode = ENTER;
        }
        app->digits[app->pin.entered++] = (char)('0' + action - GSP_HELLO_ACTION_DIGIT_0);
        if (app->pin.entered == PIN_DIGITS) {
            if (app->pin.mode == CREATE) {
                memcpy(app->first, app->digits, PIN_DIGITS);
                wipe(app->digits, sizeof(app->digits));
                app->pin = (pin_screen_t){.mode = REPEAT};
            } else {
                unsigned mismatch = 0;
                for (unsigned i = 0; i < PIN_DIGITS; ++i) {
                    mismatch |= app->first[i] ^ app->digits[i];
                }
                wipe(app->first, sizeof(app->first));
                if (app->pin.mode == REPEAT && mismatch) {
                    set_pin(app, MISMATCH);
                } else {
                    app->pin.mode = BUSY;
                    app->submitted = true;
                }
            }
        }
    } else {
        return false;
    }
    app->pin_dirty = true;
    return true;
}

static bool press_home(struct app_hello *app, gsp_hello_action_t action)
{
    if (app->panel != PANEL_HOME || app->visible_panel != PANEL_HOME || !app->current.view || app->answered || app->pending.view) {
        return false;
    }
    const bool review = is_view(app, "approve");
    const bool last = app->page + 1 == app->pages;
    if (app->camera_visible || app->camera_on) {
        if (!app->camera_visible || !app->camera_on || app->camera_abort || app->camera_busy ||
            !app->camera_bound || !app->valid || pet_now() - app->camera_at < CAMERA_GUARD_MS) return false;
        if (is_view(app, "preview") && app->live_visible && action == GSP_HELLO_ACTION_SHUTTER) {
            app->camera = APP_HELLO_CAMERA_SHUTTER;
        } else if (is_view(app, "review") && app->frozen_visible) {
            if (action == GSP_HELLO_ACTION_RETAKE) app->camera = APP_HELLO_CAMERA_RETAKE;
            if (action == GSP_HELLO_ACTION_UPLOAD) app->camera = APP_HELLO_CAMERA_UPLOAD;
        }
        if (app->camera != APP_HELLO_CAMERA_IDLE) app->camera_busy = true;
        return false;
    }
    if (action == GSP_HELLO_ACTION_OPEN_CAMERA && app->entry_visible &&
        is_view(app,"ready") && !app->nap_visible) {
        app->camera = APP_HELLO_CAMERA_OPEN;
        app->camera_on = app->camera_busy = true;
        app->camera_error = ESP_GSP_OK;
        app->camera_abort = false;
        app->gesture = NO_CONTACT;
        pet_cancel_touch(&app->pet);
        return false;
    } else if (action == GSP_HELLO_ACTION_PREVIOUS && app->page) {
        --app->page;
    } else if (action == GSP_HELLO_ACTION_NEXT && !last && (!review || !app->dwell)) {
        ++app->page;
    } else if (review && action == GSP_HELLO_ACTION_DENY) {
        app->decision = -1;
        app->answered = true;
    } else if (review && action == GSP_HELLO_ACTION_ALLOW && last && app->valid && !app->dwell) {
        app->decision = 1;
        app->answered = true;
    } else if (action == GSP_HELLO_ACTION_MORE && last && is_view(app, "more")) {
        app->more = true;
        app->answered = true;
    } else {
        return false;
    }
    return true;
}

static void touch(esp_gsp_handle_t ui, const esp_gsp_event_t *event, void *ctx)
{
    struct app_hello *app = ctx;
    gsp_hello_call_event_t call;
    if (!gsp_hello_event_decode_call(event, &call)) {
        return;
    }
    if (call.action == GSP_HELLO_ACTION_LOCK_NOW && app->current.view) {
        /* Cover the display even if a publisher owns the mailbox this instant. */
        remember(app, gsp_hello_home_set_visible(ui, false));
        app->lock_deferred = true;
        take_update(app);
        return;
    }
    if (call.action == GSP_HELLO_ACTION_CANCEL_CAMERA && app->camera_visible) {
        /* Cancellation wins even while a worker is copying or consuming a frame. */
        app->camera_error = ESP_GSP_OK;
        app->camera_abort = true;
        return;
    }
    if (app->lock_deferred || pthread_mutex_trylock(&app->lock) != 0) {
        return;
    }
    bool changed = false;
    void (*feedback)(void) = NULL;
    if (!app->pin_dirty) {
        if (app->pin.mode == OPEN) {
            changed = press_home(app, call.action);
        } else if (press_pin(app, call.action)) {
            feedback = app->pin_feedback;
        }
    }
    pthread_mutex_unlock(&app->lock);
    if (feedback) feedback();
    if (changed) {
        render(app);
    } else {
        take_update(app);
    }
}

static void publish(update_t *update, const view_t *view, const char *text)
{
    update->view = view;
    size_t n = 0;
    if (text) {
        while (n < MAX_REPLY_BYTES && text[n]) {
            ++n;
        }
        memcpy(update->text, text, n);
    }
    update->too_long = text && text[n];
    update->text[n] = '\0';
}

void app_hello_status(app_hello_handle_t app, const char *state, const char *text)
{
    if (!app || !state || pthread_mutex_lock(&app->lock) != 0) {
        return;
    }
    static const struct {
        const char *name;
        pin_mode_t mode;
    } states[] = {
        {"pin", ENTER}, {"pin_set", CREATE}, {"pin_error", WRONG}, {"pin_wait", WAIT},
        {"pin_busy", BUSY}, {"pin_blocked", BLOCKED},
    };
    for (unsigned i = 0; i < sizeof(states) / sizeof(states[0]); ++i) {
        if (!strcmp(state, states[i].name)) {
            set_pin(app, states[i].mode);
            if (app->pin.mode == BLOCKED) {
                publish(&app->pending, NULL, text);
            } else if (app->pin.mode == WAIT && text) {
                for (unsigned j = 0; j < 6 && text[j] >= '0' && text[j] <= '9'; ++j) {
                    app->pin.seconds = 10 * app->pin.seconds + (unsigned)(text[j] - '0');
                }
            }
            break;
        }
    }
    if (app->pin.mode == OPEN) {
        for (unsigned i = 0; i < sizeof(views) / sizeof(views[0]); ++i) {
            if (!strcmp(views[i].id, state)) {
                if (!strcmp(state, "preview") || !strcmp(state, "review")) {
                    if (!app->camera_on || app->camera_abort) break;
                    app->previewing = !strcmp(state, "preview");
                    if (app->previewing) reset_preview(app);
                    app->camera = APP_HELLO_CAMERA_IDLE;
                    app->camera_busy = false;
                } else close_preview(app);
                app->decision = 0;
                app->more = false;
                publish(&app->pending, &views[i], views[i].show_text ? text : NULL);
                break;
            }
        }
    }
    pthread_mutex_unlock(&app->lock);
}

void app_hello_unlock(app_hello_handle_t app)
{
    if (app && pthread_mutex_lock(&app->lock) == 0) {
        if (!app->lock_requested) {
            set_pin(app, OPEN);
        }
        pthread_mutex_unlock(&app->lock);
    }
}

void app_hello_set_pin_feedback(app_hello_handle_t app, void (*feedback)(void))
{
    if (app && pthread_mutex_lock(&app->lock) == 0) {
        app->pin_feedback = feedback;
        pthread_mutex_unlock(&app->lock);
    }
}

bool app_hello_take_pin(app_hello_handle_t app, char out[7])
{
    if (!app || !out || pthread_mutex_lock(&app->lock) != 0) {
        return false;
    }
    bool result = app->submitted;
    if (result) {
        memcpy(out, app->digits, sizeof(app->digits));
        wipe(app->digits, sizeof(app->digits));
        app->submitted = false;
    }
    pthread_mutex_unlock(&app->lock);
    return result;
}

bool app_hello_take_lock(app_hello_handle_t app)
{
    if (!app || pthread_mutex_lock(&app->lock) != 0) {
        return false;
    }
    bool result = app->lock_requested || app->lock_deferred;
    app->lock_requested = false;
    pthread_mutex_unlock(&app->lock);
    return result;
}

int app_hello_take_approval(app_hello_handle_t app)
{
    if (!app || pthread_mutex_lock(&app->lock) != 0) {
        return 0;
    }
    int decision = app->decision;
    app->decision = 0;
    pthread_mutex_unlock(&app->lock);
    return decision;
}

bool app_hello_take_more(app_hello_handle_t app)
{
    if (!app || pthread_mutex_lock(&app->lock) != 0) {
        return false;
    }
    bool request = app->more;
    app->more = false;
    pthread_mutex_unlock(&app->lock);
    return request;
}

app_hello_camera_action_t app_hello_take_camera(app_hello_handle_t app)
{
    if (!app || pthread_mutex_lock(&app->lock) != 0) return APP_HELLO_CAMERA_IDLE;
    app_hello_camera_action_t action = app->camera;
    app->camera = APP_HELLO_CAMERA_IDLE;
    if (app->pin.mode != OPEN || app->pin_dirty || app->lock_deferred || app->lock_requested ||
        app->panel != PANEL_HOME || !app->camera_on) {
        action = APP_HELLO_CAMERA_IDLE;
    } else if (app->camera_abort) {
        close_preview(app);
        action = APP_HELLO_CAMERA_CANCEL;
    }
    pthread_mutex_unlock(&app->lock);
    return action;
}

static bool camera_active(const struct app_hello *app)
{
    return app->camera_on && app->pin.mode == OPEN && !app->pin_dirty && app->panel == PANEL_HOME &&
           !app->lock_requested && !app->lock_deferred && !app->camera_abort;
}

bool app_hello_camera_cancelled(app_hello_handle_t app)
{
    if (!app || pthread_mutex_lock(&app->lock) != 0) return true;
    bool cancelled = !camera_active(app);
    pthread_mutex_unlock(&app->lock);
    return cancelled;
}

esp_gsp_err_t app_hello_camera_error(app_hello_handle_t app)
{
    return app ? atomic_load(&app->camera_error) : ESP_GSP_ERR_INVALID_ARG;
}

bool app_hello_camera_frame(app_hello_handle_t app, const uint16_t *pixels)
{
    if (!app || !pixels) return false;
    /* Large malloc uses the device's PSRAM heap. Keep the copy outside the
     * mailbox lock. Neither the worker nor the renderer reuses a borrowed buffer. */
    uint16_t *copy = malloc(CAMERA_BYTES);
    if (!copy) {
        if (!app->camera_abort) app->camera_error = ESP_GSP_ERR_NO_MEM;
        return false;
    }
    memcpy(copy, pixels, CAMERA_BYTES);
    bool accepted = false;
    if (pthread_mutex_lock(&app->lock) == 0) {
        accepted = camera_active(app) && app->previewing;
        if (accepted) {
            uint16_t *stale = app->camera_pending;
            app->camera_pending = copy;
            copy = stale;
        }
        pthread_mutex_unlock(&app->lock);
    }
    release_preview(copy);
    return accepted;
}

uint32_t app_hello_take_usage(app_hello_handle_t app)
{
    if (!app || pthread_mutex_lock(&app->lock) != 0) return 0;
    uint32_t id = 0;
    if (app->panel == PANEL_USAGE && app->pin.mode == OPEN && !app->pin_dirty && !app->pending.view &&
        !app->ticket && !app->usage_dirty && pet_now() - app->usage_at >= app->usage_delay) {
        if (++app->sequence == 0) ++app->sequence;
        id = app->ticket = app->sequence;
    }
    pthread_mutex_unlock(&app->lock);
    return id;
}

uint32_t app_hello_take_team(app_hello_handle_t app)
{
    if (!app || pthread_mutex_lock(&app->lock) != 0) return 0;
    uint32_t id = 0;
    team_state_t *s = &app->team;
    if (app->pin.mode == OPEN && !app->pin_dirty && !app->pending.view && !app->lock_deferred &&
        !app->camera_on && !s->ticket &&
        (is_view(app, "ready") || ((app->panel == PANEL_TEAM || app->panel == PANEL_QUOTA) && can_swipe(app))) &&
        pet_now() - s->checked_at >= s->delay) {
        if (++app->sequence == 0) ++app->sequence;
        id = s->ticket = app->sequence;
        s->in_flight = s->pending_count ? s->pending[0] : 0;
    }
    pthread_mutex_unlock(&app->lock);
    return id;
}

void app_hello_team_result(app_hello_handle_t app, uint32_t ticket,
                           app_hello_usage_state_t state, const app_team_t *data)
{
    if (!app || !ticket || pthread_mutex_lock(&app->lock) != 0) return;
    if (ticket == app->team.ticket && app->pin.mode == OPEN && !app->lock_deferred) {
        if (state == APP_HELLO_EXPIRED) {
            set_pin(app, LOCKING);
            app->lock_requested = true;
        } else {
            bool shown = app->panel == PANEL_TEAM && app->visible_panel == PANEL_TEAM;
            team_update(&app->team, state, data, shown, pet_now());
            if (app->panel == PANEL_QUOTA && app->team.delay > 15000 && state == APP_HELLO_LOADED)
                app->team.delay = 15000;
        }
    }
    pthread_mutex_unlock(&app->lock);
}

uint64_t app_hello_team_ack(app_hello_handle_t app, uint32_t ticket)
{
    if (!app || !ticket || pthread_mutex_lock(&app->lock) != 0) return 0;
    uint64_t id = app->pin.mode == OPEN && !app->lock_deferred && app->team.ticket == ticket ?
                  app->team.in_flight : 0;
    pthread_mutex_unlock(&app->lock);
    return id;
}

void app_hello_usage_result(app_hello_handle_t app, uint32_t ticket,
                            app_hello_usage_state_t state, const app_usage_t *data)
{
    if (!app || !ticket || pthread_mutex_lock(&app->lock) != 0) return;
    if (ticket == app->ticket && app->pin.mode == OPEN && !app->pin_dirty &&
        (!app->pending.view || background_reset(app))) {
        app->ticket = 0;
        if (state == APP_HELLO_EXPIRED) {
            set_pin(app, LOCKING);
            app->lock_requested = true;
        } else {
            if (state == APP_HELLO_LOADED && !data) state = APP_HELLO_UNAVAILABLE;
            if (state == APP_HELLO_LOADED) app->usage_pending = *data;
            app->usage_at = pet_now();
            app->usage_delay = state == APP_HELLO_LOADING ? USAGE_POLL_MS :
                state != APP_HELLO_LOADED ? USAGE_RETRY_MS :
                (data->flags & APP_USAGE_STALE) ? USAGE_RETRY_MS : USAGE_REFRESH_MS;
            app->usage_state = state;
            app->usage_dirty = true;
        }
    }
    pthread_mutex_unlock(&app->lock);
}

esp_gsp_err_t app_hello_create(esp_gsp_handle_t ui, app_hello_handle_t *out_handle)
{
    if (!out_handle) {
        return ESP_GSP_ERR_INVALID_ARG;
    }
    *out_handle = NULL;
    if (!ui) {
        return ESP_GSP_ERR_INVALID_ARG;
    }
    struct app_hello *app = calloc(1, sizeof(*app));
    if (!app) {
        return ESP_GSP_ERR_NO_MEM;
    }
    if (pthread_mutex_init(&app->lock, NULL) != 0) {
        free(app);
        return ESP_GSP_ERR_NO_MEM;
    }
    app->ui = ui;
    atomic_init(&app->lock_deferred, false);
    atomic_init(&app->visible_panel, PANEL_HOME);
    atomic_init(&app->camera_abort, false);
    atomic_init(&app->camera_error, ESP_GSP_OK);
    app->decode = calloc(1,sizeof(*app->decode));
    if (!app->decode) {
        pthread_mutex_destroy(&app->lock);
        free(app);
        return ESP_GSP_ERR_NO_MEM;
    }
    atomic_init(&app->decode->refs,1);
    atomic_init(&app->decode->result,0);
    atomic_init(&app->decode->busy,false);
    app->pin.mode = BOOT;
    app->pin_dirty = true;
    app->timer = esp_gsp_timer_create(ui, TICK_MS, tick, app);
    if (!app->timer) {
        drop_decode(app->decode);
        pthread_mutex_destroy(&app->lock);
        free(app);
        return ESP_GSP_ERR_NO_MEM;
    }
    esp_gsp_err_t err = esp_gsp_set_pointer_observer(ui, pet_pointer, app);
    if (err == ESP_GSP_OK) err = esp_gsp_on_event(ui, touch, app);
    if (err != ESP_GSP_OK) {
        if (esp_gsp_set_pointer_observer(ui, NULL, NULL) == ESP_GSP_OK &&
            esp_gsp_timer_delete(ui, app->timer) == ESP_GSP_OK) {
            drop_decode(app->decode);
            pthread_mutex_destroy(&app->lock);
            free(app);
        } else {
            *out_handle = app;
        }
        return err;
    }
    *out_handle = app;
    return ESP_GSP_OK;
}

esp_gsp_err_t app_hello_read(app_hello_handle_t app, app_hello_snapshot_t *snapshot)
{
    if (!app || !snapshot) {
        return ESP_GSP_ERR_INVALID_ARG;
    }
    *snapshot = app->diagnostics;
    return ESP_GSP_OK;
}

esp_gsp_err_t app_hello_destroy(app_hello_handle_t *handle)
{
    if (!handle) {
        return ESP_GSP_ERR_INVALID_ARG;
    }
    struct app_hello *app = *handle;
    if (!app) {
        return ESP_GSP_OK;
    }
    esp_gsp_err_t detach = esp_gsp_set_pointer_observer(app->ui, NULL, NULL);
    if (detach != ESP_GSP_OK) return detach;
    detach = esp_gsp_on_event(app->ui, NULL, NULL);
    if (detach != ESP_GSP_OK) {
        return detach;
    }
    if (app->timer) {
        esp_gsp_err_t err = esp_gsp_timer_delete(app->ui, app->timer);
        if (err != ESP_GSP_OK) {
            return err;
        }
        app->timer = NULL;
    }
    if (app->camera_bound) {
        esp_gsp_err_t err = esp_gsp_canvas_stop(app->ui, GSP_HELLO_BIND_VIEWFINDER);
        if (err != ESP_GSP_OK) return err;
        app->camera_bound = false;
    }
    reset_preview(app);
    if (pthread_mutex_destroy(&app->lock) != 0) {
        return ESP_GSP_ERR_INVALID_STATE;
    }
    drop_decode(app->decode);
    wipe(app, sizeof(*app));
    free(app);
    *handle = NULL;
    return ESP_GSP_OK;
}
