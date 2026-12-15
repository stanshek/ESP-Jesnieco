// SPDX-License-Identifier: Apache-2.0
// Modified for the Jesnieco source distribution. See the repository NOTICE.
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#include "app_hello.h"
#include "gsp_sim_bridge.h"

/* The simulator has no network, audio or physical key. Provide synthetic worker
 * events only here, with the same UI controller and timer as the target. */
static struct {
    app_hello_handle_t controller;
    void *demo;
    void *worker;
    unsigned step;
    unsigned wait_ticks;
    enum { SIM_CLOSED, SIM_PREVIEW, SIM_REVIEW, SIM_READING } camera;
    uint32_t camera_at;
    unsigned frame;
    const char *team_mode, *team_gate;
    uint32_t team_ticket;
    bool center_seen;
    bool reject_first;
    bool lit;
} backend;

static void show(const char *state)
{
    const char *text = getenv("HERMES_SIM_TEXT");
    if (!state) {
        state = "ready";
    }
    if (!text && !strcmp(state, "approve")) {
        text = "请求执行以下操作\n工具：write_file\n保存位置：Documents\n文件：示例.txt\n"
               "内容：今天的实验完成。\n仅作离线测试。\n请核对内容。\n末页：允许本次保存吗？";
    }
    if (!text && !strcmp(state, "more")) {
        text = "这是第一段回答，请点击继续。";
    }
    app_hello_status(backend.controller, state, text);
}

/* Optional, synthetic board. The test runner atomically replaces a local file
 * containing four decimal values: ambient light (0..100), PIR, upper, lower. */
static void poll_sensors(app_hello_handle_t app)
{
    const char *path = getenv("HERMES_SIM_SENSORS");
    if (!path || !*path) return;
    FILE *input = fopen(path, "r");
    if (!input) return;
    unsigned light, motion, upper, lower;
    int count = fscanf(input, "%3u %1u %1u %1u", &light, &motion, &upper, &lower);
    fclose(input);
    if (count != 4 || light > 100 || motion > 1 || upper > 1 || lower > 1) return;

    const app_hello_environment_t sample = {
        .present = true, .light = (uint8_t)light, .motion = motion != 0,
        .upper = upper != 0, .lower = lower != 0,
    };
    app_hello_lights_t lights = {0};
    app_hello_environment(app, &sample, &lights);
    bool lit = false;
    for (size_t i = 0; i < sizeof(lights.rgb) / sizeof(lights.rgb[0]); ++i) {
        if (lights.rgb[i][0] || lights.rgb[i][1] || lights.rgb[i][2]) lit = true;
    }
    if (lit != backend.lit) {
        fprintf(stderr, "Jesnieco: synthetic lights %s\n", lit ? "on" : "off");
        backend.lit = lit;
    }
}

/* Draw a moving sailboat in native RGB565. No file, device or network I/O.
 * The shared controller retains the last accepted frame when we stop drawing. */
static bool lake_frame(app_hello_handle_t app)
{
    static uint16_t pixels[240 * 320];
    const int t = (int)(backend.frame++ % 144);
    const int mast = 74 + (t <= 72 ? t : 144 - t);
    for (int y = 0; y < 320; ++y) {
        for (int x = 0; x < 240; ++x) {
            int dx = x - 162, dy = y - 113;
            int r = 86 + y, g = 105 + y / 2, b = 177 - y / 4;
            if (dx * dx + dy * dy < 29 * 29) {
                r = 255; g = 241; b = 186;
            }
            if (y >= 108 + abs(x - 40) / 2 || y >= 123 + abs(x - 213) / 2) {
                r = 113; g = 94; b = 148;
            }
            if (y >= 134 + x / 3 || y >= 206 - x / 4) {
                r = 55; g = 63; b = 105;
            }
            if (y >= 170) {
                int wave = (13 * y + t) % 16;
                r = 239 - (y - 170); g = 162 - (y - 170) / 2; b = 151;
                if (wave < 6 && abs(dx + 2 * wave - 6) < 15 + (y - 170) / 5) {
                    r = 255; g = 207; b = 154;
                }
            }
            dx = x - mast;
            if (y >= 143 && y <= 222 && dx >= (143 - y) / 2 && dx <= 0) {
                r = 255; g = 249; b = 230;
            }
            if (dx >= 4 && y >= 161 + 2 * dx && y <= 222) {
                r = 255; g = 208; b = 168;
            }
            if (y >= 226 && y < 239 && abs(dx) <= 48 - (y - 226)) {
                r = 37; g = 42; b = 78;
            }
            pixels[240 * y + x] = (uint16_t)(((r >> 3) << 11) | ((g >> 2) << 5) | (b >> 3));
        }
    }
    return app_hello_camera_frame(app, pixels);
}

static void poll_camera(app_hello_handle_t app)
{
    app_hello_camera_action_t action = app_hello_take_camera(app);
    if (action == APP_HELLO_CAMERA_IDLE && backend.camera == SIM_CLOSED) return;
    struct timespec ts = {0};
    clock_gettime(CLOCK_MONOTONIC, &ts);
    uint32_t now = (uint32_t)(ts.tv_sec * 1000 + ts.tv_nsec / 1000000);
    uint32_t elapsed = now - backend.camera_at;
    if (backend.camera == SIM_READING) {
        if (elapsed >= 2200) {
            backend.camera = SIM_CLOSED;
            fprintf(stderr, "Jesnieco: synthetic camera reply\n");
            app_hello_status(app, "reply", "夕阳下，白帆船驶过湖面。");
        }
        return;
    }
    if (action == APP_HELLO_CAMERA_CANCEL || app_hello_camera_cancelled(app) ||
        (backend.camera != SIM_CLOSED && elapsed >= 45000)) {
        backend.camera = SIM_CLOSED;
        fprintf(stderr, "Jesnieco: synthetic camera cancel\n");
        app_hello_status(app, "ready", NULL);
    } else if ((action == APP_HELLO_CAMERA_OPEN && backend.camera == SIM_CLOSED) ||
               (action == APP_HELLO_CAMERA_RETAKE && backend.camera == SIM_REVIEW)) {
        fprintf(stderr, "Jesnieco: synthetic camera %s\n", backend.camera == SIM_REVIEW ? "retake" : "open");
        backend.camera = SIM_PREVIEW;
        backend.camera_at = now;
        app_hello_status(app, "preview", NULL);
    } else if (backend.camera == SIM_PREVIEW) {
        if (getenv("JESNIECO_SIM_NO_CAMERA")) {
            backend.camera = SIM_CLOSED;
            fprintf(stderr, "Jesnieco: synthetic camera absent\n");
            app_hello_status(app, "error", "未找到摄像头，请关机检查左槽");
        } else if (getenv("JESNIECO_SIM_BAD_FRAMES")) {
            if (elapsed < 600) return;
            backend.camera = SIM_CLOSED;
            fprintf(stderr, "Jesnieco: synthetic camera incomplete\n");
            app_hello_status(app, "error", "相机首帧不完整 (260)");
        } else if (action == APP_HELLO_CAMERA_SHUTTER) {
            backend.camera = SIM_REVIEW;
            backend.camera_at = now;
            fprintf(stderr, "Jesnieco: synthetic camera shutter\n");
            app_hello_status(app, "review", NULL);
        } else if (!lake_frame(app)) {
            backend.camera = SIM_CLOSED;
            app_hello_status(app, "error", "显示取景画面失败");
        }
    } else if (backend.camera == SIM_REVIEW && action == APP_HELLO_CAMERA_UPLOAD) {
        backend.camera = SIM_READING;
        backend.camera_at = now;
        fprintf(stderr, "Jesnieco: synthetic camera upload\n");
        app_hello_status(app, "reading", NULL);
    }
}

/* One response per ticket. The optional test gate holds the first response
 * until the native screen is asleep. These fixtures never contact a server. */
static void poll_team(app_hello_handle_t app)
{
    if (!backend.team_mode) return;
    static const app_team_t sample = {
        .hour = 11, .minute = 28, .event = 42, .item_count = 9, .quota_count = 5,
        .rows = {
            [0] = {.flags = APP_TEAM_PRESENT, .state = APP_TEAM_WAITING,
                   .kind = APP_TEAM_KIND_CODE, .waiting = 1, .approval = 1,
                   .waiting_event = 17, .done = 1, .running = 1, .age = 2},
            [1] = {.flags = APP_TEAM_PRESENT | APP_TEAM_PROCESS | APP_TEAM_OPEN,
                   .state = APP_TEAM_DONE, .kind = APP_TEAM_KIND_CHAT, .done = 1, .age = 8},
            [2] = {.flags = APP_TEAM_PRESENT, .state = APP_TEAM_FAILED,
                   .kind = APP_TEAM_KIND_JOB, .failed = 1, .fresh = 1, .age = 24},
            [3] = {.flags = APP_TEAM_PRESENT, .state = APP_TEAM_WAITING,
                   .kind = APP_TEAM_KIND_CODE, .waiting = 1, .age = 3, .waiting_event = 23,
                   .remote_total = 2, .remote_online = 2, .local_ready = 1},
            [4] = {.flags = APP_TEAM_PRESENT | APP_TEAM_PROCESS | APP_TEAM_OPEN},
            [5] = {.flags = APP_TEAM_PRESENT | APP_TEAM_PROCESS},
            [6] = {.flags = APP_TEAM_PRESENT | APP_TEAM_PROCESS | APP_TEAM_OPEN,
                   .state = APP_TEAM_FAILED, .kind = APP_TEAM_KIND_BOARD,
                   .failed = 1, .interrupted = 1, .running = 1, .age = 11},
        },
        .items = {
            {101, 0, APP_ITEM_APPROVAL,     2, "提交头像更新"},
            {102, 3, APP_ITEM_WAITING,      3, "选择远端测试环境"},
            {103, 6, APP_ITEM_INTERRUPTED, 11, "整理测试记录"},
            {104, 2, APP_ITEM_FAILED,      24, "同步工作日历"},
            {105, 0, APP_ITEM_UNREAD,       4, "相机预览回归"},
            {106, 1, APP_ITEM_UNREAD,       8, "本周产品动态"},
            {107, 2, APP_ITEM_FRESH,       15, "整理今日待办"},
            {108, 0, APP_ITEM_RUNNING,      1, "检查固件包"},
            {109, 6, APP_ITEM_RUNNING,      5, "分析运行日志"},
        },
        .quotas = {
            {APP_QUOTA_CODEX, 72, 48, 0, 4838, "周", ""},
            {APP_QUOTA_GEMINI, 31, 52, 0, 156, "5h", ""},
            {APP_QUOTA_GEMINI, 57, 40, 0, 4032, "周", ""},
            {APP_QUOTA_GROK, 12, 30, 0, 3024, "周", ""},
            {APP_QUOTA_DEEPSEEK, APP_QUOTA_UNKNOWN, APP_QUOTA_UNKNOWN, 0,
             UINT32_MAX, "余额", "¥82.60"},
        },
    };
    if (!backend.team_ticket) backend.team_ticket = app_hello_take_team(app);
    if (backend.team_ticket && backend.team_gate) {
        FILE *gate = fopen(backend.team_gate, "r");
        if (!gate) return;
        fclose(gate);
        backend.team_gate = NULL;
    }
    if (backend.team_ticket) {
        bool legacy = !strcmp(backend.team_mode, "team-offline");
        uint64_t ack = app_hello_team_ack(app, backend.team_ticket);
        if (ack) {
            bool fresh = !legacy && !backend.center_seen && ack == sample.items[6].id;
            fprintf(stderr, "Jesnieco: synthetic team %s\n", fresh ? "seen" : "bad_ack");
            if (fresh) backend.center_seen = true;
        }
        static app_team_t snapshot;
        snapshot = sample;
        if (backend.center_seen) {
            snapshot.event++;
            snapshot.rows[2].fresh = 0;
            snapshot.item_count--;
            memmove(&snapshot.items[6], &snapshot.items[7], 2 * sizeof(snapshot.items[0]));
            snapshot.items[snapshot.item_count] = (app_team_item_t){0};
        }
        fprintf(stderr, "Jesnieco: synthetic team %s %u\n", legacy ? "legacy" : "loaded",
                (unsigned)backend.team_ticket);
        app_hello_team_result(app, backend.team_ticket, legacy ? APP_HELLO_LEGACY : APP_HELLO_LOADED,
                              legacy ? NULL : &snapshot);
        backend.team_ticket = 0;
    }
}

/* Input must be synthetic. No credential is stored or compared by this adapter. */
static void poll_worker(esp_gsp_handle_t ui, void *context)
{
    (void)ui;
    app_hello_handle_t app = context;
    poll_sensors(app);
    if (app_hello_take_lock(app)) {
        if (backend.camera != SIM_CLOSED) fprintf(stderr, "Jesnieco: synthetic camera lock\n");
        if (backend.team_mode) fprintf(stderr, "Jesnieco: synthetic team lock\n");
        backend.team_ticket = 0;
        backend.camera = SIM_CLOSED;
        app_hello_status(app, "pin", NULL);
    } else {
        poll_camera(app);
        poll_team(app);
    }
    char digits[7];
    if (app_hello_take_pin(app, digits)) {
        volatile char *p = digits;
        for (unsigned i = 0; i < sizeof(digits); ++i) {
            p[i] = 0;
        }
        backend.wait_ticks = 8;
    } else if (backend.wait_ticks && !--backend.wait_ticks) {
        if (backend.reject_first) {
            backend.reject_first = false;
            app_hello_status(app, "pin_error", NULL);
        } else {
            app_hello_unlock(app);
            show(getenv("HERMES_SIM_AFTER"));
        }
    }
    int decision = app_hello_take_approval(app);
    if (decision) {
        app_hello_status(app, "reply", decision > 0 ? "已允许一次。" : "已拒绝。");
    }
    if (app_hello_take_more(app)) {
        app_hello_status(app, "reply", "这是下一段回答。");
    }
    uint32_t ticket = app_hello_take_usage(app);
    if (ticket) {
        static const app_usage_t sample = {
            .days = {8200000, 16400000, 9950000, 6600000, 14100000, 18800000, 12460000},
            .counts = {8540000, 3120000, 800000}, .names = {"Codex", "Hermes", "Gemini"},
            .weekday = 0, .hour = 11, .minute = 28, .active = 2, .expected = 2
        };
        static const app_usage_t empty = {.hour = 9, .minute = 3, .active = 2, .expected = 2};
        const char *mode = getenv("HERMES_SIM_USAGE");
        if (!mode) mode = "sample";
        app_hello_usage_state_t state = !strcmp(mode, "error") ? APP_HELLO_UNAVAILABLE :
            !strcmp(mode, "missing") ? APP_HELLO_NO_SYNC :
            !strcmp(mode, "loading") ? APP_HELLO_LOADING :
            !strcmp(mode, "legacy") ? APP_HELLO_LEGACY : APP_HELLO_LOADED;
        static app_usage_t preview;
        preview = !strcmp(mode, "empty") ? empty : sample;
        if (!strcmp(mode, "partial")) {
            preview.flags = APP_USAGE_PARTIAL | APP_USAGE_STALE;
            preview.active = 1;
        }
        if (!strcmp(mode, "tools")) preview.flags = APP_USAGE_TOOL_GAP;
        app_hello_usage_result(app, ticket, state, &preview);
    }
}

static void advance(esp_gsp_handle_t ui, void *context)
{
    (void)ui;
    static const char *const states[] = {
        "wifi", "setup", "check", "ready", "record", "think",
        "speak", "reply", "record", "error", "ready",
    };
    const char *state = states[backend.step];
    backend.step = (backend.step + 1) % (sizeof(states) / sizeof(states[0]));
    const char *text = "今天先挑一件最重要的事，留出半小时专心完成它。";
    if (!strcmp(state, "error")) {
        text = "没有连上 Bridge，请检查网络。";
    } else if (!strcmp(state, "setup")) {
        text = "请在 Vibe Mode 中设置 Wi-Fi。";
    }
    app_hello_status(context, state, text);
}

esp_gsp_err_t gsp_bridge_app_init(esp_gsp_handle_t ui)
{
    const esp_gsp_err_t err = app_hello_create(ui, &backend.controller);
    if (err != ESP_GSP_OK) {
        return err;
    }
    backend.wait_ticks = 0;
    backend.camera = SIM_CLOSED;
    backend.frame = 0;
    backend.team_mode = getenv("JESNIECO_SIM_TEAM");
    backend.team_gate = getenv("JESNIECO_SIM_TEAM_GATE");
    backend.team_ticket = 0;
    backend.center_seen = false;
    backend.lit = false;
    backend.reject_first = getenv("HERMES_SIM_REJECT_FIRST") != NULL;
    backend.worker = esp_gsp_timer_create(ui, 100, poll_worker, backend.controller);
    if (!backend.worker) {
        return ESP_GSP_ERR_NO_MEM;
    }
    const char *state = getenv("HERMES_SIM_STATE");
    if (!state) {
        state = "pin";
    }
    if (strncmp(state, "pin", 3)) {
        app_hello_unlock(backend.controller);
    }
    if (!strcmp(state, "demo")) {
        backend.step = 0;
        advance(ui, backend.controller);
        backend.demo = esp_gsp_timer_create(ui, 1000, advance, backend.controller);
        if (!backend.demo) {
            return ESP_GSP_ERR_NO_MEM;
        }
    } else {
        show(state);
    }
    return ESP_GSP_OK;
}

void gsp_bridge_app_deinit(esp_gsp_handle_t ui)
{
    if (backend.worker && esp_gsp_timer_delete(ui, backend.worker) != ESP_GSP_OK) {
        fprintf(stderr, "Jesnieco worker timer cleanup failed\n");
    }
    backend.worker = NULL;
    if (backend.demo && esp_gsp_timer_delete(ui, backend.demo) != ESP_GSP_OK) {
        fprintf(stderr, "Jesnieco demo timer cleanup failed\n");
    }
    backend.demo = NULL;
    app_hello_snapshot_t snapshot;
    if (app_hello_read(backend.controller, &snapshot) == ESP_GSP_OK) {
        fprintf(stderr, "Jesnieco: updates=%u, last_error=%d\n",
                (unsigned)snapshot.count, (int)snapshot.last_error);
    }
    const esp_gsp_err_t err = app_hello_destroy(&backend.controller);
    if (err != ESP_GSP_OK) {
        fprintf(stderr, "Jesnieco: cleanup failed (%d)\n", err);
    }
}
