// SPDX-License-Identifier: Apache-2.0
// Modified for the Jesnieco source distribution. See the repository NOTICE.
#include "team_view.h"
#include "bundle_gsp.h"
#include <stdio.h>
#include <string.h>

enum { PAGE_ROWS = 4, TABS = 3, BACK = 4, ROW_FIRST = 5 };
static const char *const names[] = {
    "Codex", "Grok Bot", "Hermes", "T3 Code", "Gemini", "Muse", "DeepSeek", "Antigravity"
};
_Static_assert(sizeof(names) / sizeof(names[0]) == APP_TEAM_ROWS, "Unexpected source table");
static const char *const types[] = {
    "", "待授权", "待输入", "已中断", "失败", "未读", "新完成", "运行中"
};
static const char *const guidance[] = {
    "", "请到原助手中确认授权", "请到原助手中回复", "请到原助手中决定是否继续",
    "请到原助手中查看失败原因", "已读状态由原助手记录",
    "此处仅消除本机的新完成提醒", "请到原助手中查看进度"
};

typedef struct {
    unsigned actions, unread, fresh, connected, visible, total, tab, page, pages;
    bool assistants;
    uint8_t ids[APP_TEAM_ITEMS]; /* Source indices or task indices, never mixed. */
} list_t;

static unsigned actions(const app_team_row_t *r)
{
    return r->waiting + r->failed;
}

static unsigned inbox(const app_team_row_t *r)
{
    return r->done + r->fresh;
}

/* Use identical ordering and bounds for rendering and touch. Summary counts
 * cover the full source; only the wire's bounded list may be paged through. */
static list_t entries(const app_team_t *d, const team_cursor_t *cursor)
{
    list_t l = {.tab = cursor->tab, .page = cursor->page};
    for (unsigned i = 0; i < APP_TEAM_ROWS; ++i) {
        const app_team_row_t *r = &d->rows[i];
        if (!(r->flags & APP_TEAM_PRESENT)) continue;
        l.actions += actions(r);
        l.unread += r->done;
        l.fresh += r->fresh;
        l.connected += r->state != APP_TEAM_UNAVAILABLE;
    }
    if (!l.tab) l.tab = l.actions ? TEAM_ACTIONS :
                        l.unread + l.fresh ? TEAM_INBOX : TEAM_ASSISTANTS;
    l.assistants = l.tab == TEAM_ASSISTANTS && !cursor->source;
    if (l.assistants) {
        for (unsigned i = 0; i < APP_TEAM_ROWS; ++i) {
            if (d->rows[i].flags & APP_TEAM_PRESENT) l.ids[l.visible++] = i;
        }
        l.total = l.visible;
    } else {
        if (cursor->source) {
            const app_team_row_t *r = &d->rows[cursor->source - 1];
            l.total = actions(r) + inbox(r) + r->running;
        } else {
            l.total = l.tab == TEAM_ACTIONS ? l.actions : l.unread + l.fresh;
        }
        for (unsigned i = 0; i < d->item_count; ++i) {
            const app_team_item_t *t = &d->items[i];
            if (cursor->source ? t->source + 1u == cursor->source :
                l.tab == TEAM_ACTIONS ? t->type <= APP_ITEM_FAILED :
                t->type == APP_ITEM_UNREAD || t->type == APP_ITEM_FRESH) {
                l.ids[l.visible++] = i;
            }
        }
    }
    l.pages = l.visible ? (l.visible + PAGE_ROWS - 1) / PAGE_ROWS : 1;
    if (l.page >= l.pages) l.page = l.pages - 1;
    return l;
}

static int hit(const team_cursor_t *c, int x, int y)
{
    if (x < 30 || x >= 450) return 0;
    if (y >= 76 && y < 122) {
        if (c->source || c->detail.id) return x < 132 ? BACK : 0;
        return 1 + (x - 30) / 140;
    }
    if (c->detail.id || y < 132 || y >= 132 + 66 * PAGE_ROWS || (y-132)%66 >= 61) return 0;
    return ROW_FIRST + (y-132)/66;
}

bool team_cursor_tap(team_cursor_t *c, const app_team_t *d, int x0, int y0, int x1, int y1)
{
    if (!c || !d) return false;
    const int target = hit(c, x0, y0);
    if (!target || hit(c, x1, y1) != target) return false;
    if (target == BACK) {
        if (c->detail.id) c->detail = (app_team_item_t){0};
        else *c = (team_cursor_t){.tab = TEAM_ASSISTANTS, .page = c->assistants_page};
    } else if (target <= TABS) {
        *c = (team_cursor_t){.tab = (unsigned)target};
    } else {
        list_t l = entries(d, c);
        unsigned index = l.page * PAGE_ROWS + target - ROW_FIRST;
        if (index >= l.visible) return false;
        c->tab = l.tab;
        if (l.assistants) {
            c->source = l.ids[index] + 1;
            c->assistants_page = l.page;
            c->page = 0;
        } else {
            c->page = l.page;
            c->detail = d->items[l.ids[index]];
        }
    }
    return true;
}

bool team_cursor_scroll(team_cursor_t *c, const app_team_t *d, int dy)
{
    if (!c || !d || c->detail.id || !dy) return false;
    list_t l = entries(d, c);
    if ((dy > 0 && !l.page) || (dy < 0 && l.page + 1 >= l.pages)) return false;
    c->tab = l.tab;
    c->page = dy < 0 ? l.page + 1 : l.page - 1;
    return true;
}

typedef esp_gsp_err_t (*text_fn)(esp_gsp_handle_t, const char *);
typedef esp_gsp_err_t (*show_fn)(esp_gsp_handle_t, bool);

static const struct { text_fn text; show_fn selected; } tabs[TABS] = {
#define TAB(i) {gsp_hello_team_tab_##i##_set_text, gsp_hello_team_pick_##i##_set_visible}
    TAB(0), TAB(1), TAB(2)
#undef TAB
};
static const struct { text_fn title, meta, status; show_fn show, alert; } rows[PAGE_ROWS] = {
#define ROW(i) {gsp_hello_team_title_##i##_set_text, gsp_hello_team_meta_##i##_set_text, \
                gsp_hello_team_status_##i##_set_text, gsp_hello_team_row_##i##_set_visible, \
                gsp_hello_team_alert_##i##_set_visible}
    ROW(0), ROW(1), ROW(2), ROW(3)
#undef ROW
};
static const text_fn lines[] = {
    gsp_hello_team_line_0_set_text, gsp_hello_team_line_1_set_text, gsp_hello_team_line_2_set_text
};

static void age_text(unsigned age, char *s, size_t capacity)
{
    unsigned unit = age < 60 ? 1 : age < 1440 ? 60 : 1440;
    if (!age) snprintf(s, capacity, "刚刚");
    else snprintf(s, capacity, "%u %s前", age / unit, unit == 1 ? "分钟" : unit == 60 ? "小时" : "天");
}

/* Title bytes are validated by the AIC3 decoder. Budget for the existing
 * 24 px reply font, then split only at code point boundaries. */
static const char *title_line(const char *p, char *out, unsigned width, bool last)
{
    const char *start = p;
    unsigned used = 0;
    while (*p) {
        unsigned char ch = (unsigned char)*p;
        unsigned step = ch < 128 ? 1 : ch < 224 ? 2 : ch < 240 ? 3 : 4;
        unsigned pixels = ch >= 128 || strchr("WMwm@%", ch) ? 24 :
                          strchr("ilI., #'-:/", ch) ? 12 :
                          ch >= '0' && ch <= '9' ? 14 : 18;
        if (used + pixels + (last && p[step] ? 24u : 0u) > width) break;
        used += pixels;
        p += step;
    }
    memcpy(out, start, (size_t)(p - start));
    strcpy(out + (p - start), last && *p ? "…" : "");
    return p;
}

static const char *task_name(const app_team_item_t *t, char fallback[24])
{
    if (*t->title) return t->title;
    snprintf(fallback, 24, "任务 #%04X", (unsigned)t->id & 0xffffu);
    return fallback;
}

static const char *activity(const app_team_row_t *r)
{
    if (r->flags & APP_TEAM_PROCESS) return r->flags & APP_TEAM_OPEN ? "已打开" : "未启动";
    return "未知";
}

typedef struct {
    char title[APP_TEAM_TITLE + 4], meta[72], status[36];
    bool urgent;
} row_text_t;

static void source_row(row_text_t *v, const app_team_row_t *r, unsigned source)
{
    snprintf(v->title, sizeof(v->title), "%s", names[source]);
    unsigned pending = actions(r), unseen = inbox(r);
    if (r->remote_total) {
        snprintf(v->meta, sizeof(v->meta), "%s远端 %u/%u", r->local_ready ? "本机 · " : "",
                 r->remote_online, r->remote_total);
    } else if (r->state == APP_TEAM_UNAVAILABLE) {
        snprintf(v->meta, sizeof(v->meta), "任务状态未接入");
    } else if (pending || unseen) {
        snprintf(v->meta, sizeof(v->meta), "待处理 %u · 待查看 %u", pending, unseen);
    } else {
        snprintf(v->meta, sizeof(v->meta), "%s", r->running ? "任务运行中" : "暂无任务");
    }
    v->urgent = pending != 0;
    if (r->state == APP_TEAM_UNAVAILABLE) {
        snprintf(v->status, sizeof(v->status), "%s", activity(r));
    } else if (pending || unseen || r->running) {
        unsigned count = pending ? pending : unseen ? unseen : r->running;
        snprintf(v->status, sizeof(v->status), "%s %u",
                 pending ? "待处理" : unseen ? "待查看" : "运行中", count);
    } else {
        snprintf(v->status, sizeof(v->status), "%s", r->remote_online < r->remote_total ||
                 (r->remote_total && !r->local_ready) ? "未知" : "空闲");
    }
}

static void task_row(row_text_t *v, const app_team_item_t *t)
{
    char age[28], fallback[24];
    age_text(t->age, age, sizeof(age));
    title_line(task_name(t, fallback), v->title, 272, true);
    snprintf(v->meta, sizeof(v->meta), "%s · %s", names[t->source], age);
    snprintf(v->status, sizeof(v->status), "%s", types[t->type]);
    v->urgent = t->type <= APP_ITEM_FAILED;
}

static void footer(char *value, size_t size, const app_team_t *data, const team_cursor_t *c,
                   const list_t *l)
{
    const char *hint = "点按查看任务详情";
    char info[64];
    if (c->detail.id) {
        hint = "任务状态以原助手为准";
    } else if (l->visible < l->total) {
        hint = "仅显示部分明细";
    } else if (l->assistants) {
        hint = "点按查看任务";
    } else if (c->source) {
        const app_team_row_t *r = &data->rows[c->source - 1];
        if (r->state == APP_TEAM_UNAVAILABLE) hint = " ";
        else {
            snprintf(info, sizeof(info), "待处理 %u · 待查看 %u · 运行 %u",
                     actions(r), inbox(r), r->running);
            hint = info;
        }
    } else if (l->tab == TEAM_INBOX) {
        snprintf(info, sizeof(info), "原生未读 %u · 新完成 %u", l->unread, l->fresh);
        hint = info;
    } else if (!l->visible) hint = " ";
    if (l->pages > 1 && !c->detail.id)
        snprintf(value, size, "%s · 上下滑 %u/%u", hint, l->page + 1, l->pages);
    else snprintf(value, size, "%s", hint);
}

esp_gsp_err_t team_view(esp_gsp_handle_t ui, app_hello_usage_state_t state,
                        const app_team_t *data, const team_cursor_t *cursor)
{
    esp_gsp_err_t result = ESP_GSP_OK;
    /* Clear all hidden fields even if a previous setter failed. */
#define SET(expr) do { esp_gsp_err_t err = (expr); if (err != ESP_GSP_OK) result = err; } while (0)
    if (state != APP_HELLO_LOADED) data = NULL;
    const team_cursor_t empty = {0};
    const team_cursor_t *c = data && cursor ? cursor : &empty;
    const list_t l = data ? entries(data, c) : (list_t){0};
    const app_team_item_t *task = c->detail.id ? &c->detail : NULL;
    const bool nested = task || c->source;
    const bool loading = state == APP_HELLO_LOADING;
    char value[112];
    if (data) snprintf(value, sizeof(value), "更新 %02u:%02u", data->hour, data->minute);
    SET(gsp_hello_team_time_set_text(ui, data ? value : loading ? "正在更新" : "未更新"));
    SET(gsp_hello_team_tabs_set_visible(ui, !nested));
    SET(gsp_hello_team_back_set_visible(ui, nested));
    SET(gsp_hello_team_source_set_text(ui, task ? names[task->source] : c->source ? names[c->source-1] : " "));
    static const char *const tab_labels[TABS] = {"待处理", "待查看", "全部助手"};
    for (unsigned i = 0; i < TABS; ++i) {
        unsigned count = i == 0 ? l.actions : l.unread + l.fresh;
        if (l.connected && i < 2)
            snprintf(value, sizeof(value), "%s %u", tab_labels[i], count);
        else snprintf(value, sizeof(value), "%s", tab_labels[i]);
        SET(tabs[i].text(ui, value));
        SET(tabs[i].selected(ui, l.tab == i + 1));
    }

    for (unsigned i = 0; i < PAGE_ROWS; ++i) {
        unsigned pos = PAGE_ROWS * l.page + i;
        bool visible = !task && pos < l.visible;
        row_text_t v = {0};
        if (visible) {
            unsigned index = l.ids[pos];
            if (l.assistants) source_row(&v, &data->rows[index], index);
            else task_row(&v, &data->items[index]);
        }
        SET(rows[i].title(ui, visible ? v.title : " "));
        SET(rows[i].meta(ui, visible ? v.meta : " "));
        SET(rows[i].status(ui, visible ? v.status : " "));
        SET(rows[i].alert(ui, v.urgent));
        SET(rows[i].show(ui, visible));
    }

    const char *message = " ", *hint = " ";
    if (!data) {
        message = loading ? "正在读取工作状态" :
                  state == APP_HELLO_LEGACY ? "请更新 Bridge 服务" : "暂时无法获取工作状态";
        if (!loading) hint = "请检查连接 · 稍后自动重试";
    } else if (!task && !l.visible) {
        if (l.assistants) message = "暂未检测到助手";
        else if (c->source && !data->rows[c->source - 1].state) {
            const app_team_row_t *r = &data->rows[c->source - 1];
            message = "任务状态未接入";
            if (r->flags & APP_TEAM_PROCESS)
                hint = r->flags & APP_TEAM_OPEN ? "应用已打开" : "应用未启动";
        } else if (l.total) {
            message = "请在原助手查看任务";
        } else if (!l.connected) {
            message = "任务状态暂不可用";
        } else {
            message = c->source ? "暂无任务" :
                      l.tab == TEAM_ACTIONS ? "暂无待处理任务" : "暂无待查看任务";
            hint = "仅统计已接入来源";
        }
    }
    SET(gsp_hello_team_empty_set_text(ui, message));
    SET(gsp_hello_team_hint_set_text(ui, hint));
    SET(gsp_hello_team_card_set_visible(ui, task != NULL));
    SET(gsp_hello_team_category_set_text(ui, task ? types[task->type] : " "));
    if (task) age_text(task->age, value, sizeof(value));
    SET(gsp_hello_team_age_set_text(ui, task ? value : " "));
    char fallback[24];
    const char *p = task ? task_name(task, fallback) : "";
    for (unsigned i = 0; i < 3; ++i) {
        char line[APP_TEAM_TITLE + 4];
        if (*p) p = title_line(p, line, 376, i == 2);
        else strcpy(line, " ");
        SET(lines[i](ui, line));
    }
    SET(gsp_hello_team_next_set_text(ui, task ? guidance[task->type] : " "));
    if (data) footer(value, sizeof(value), data, c, &l);
    SET(gsp_hello_team_detail_set_text(ui, data ? value : " "));
#undef SET
    return result;
}
