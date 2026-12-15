// SPDX-License-Identifier: Apache-2.0
// Modified for the Jesnieco source distribution. See the repository NOTICE.
#include "quota_view.h"
#include "bundle_gsp.h"
#include <stdio.h>

typedef esp_gsp_err_t (*text_fn)(esp_gsp_handle_t, const char *);
typedef esp_gsp_err_t (*show_fn)(esp_gsp_handle_t, bool);
typedef esp_gsp_err_t (*bar_fn)(esp_gsp_handle_t, int32_t);

static const struct {
    text_fn name, reset, value, status;
    show_fn row, track, alert, mark;
    bar_fn bar, hot;
    gsp_component_key_t marker;
} rows[] = {
#define ROW(i) { gsp_hello_quota_name_##i##_set_text, gsp_hello_quota_reset_##i##_set_text, \
                 gsp_hello_quota_value_##i##_set_text, gsp_hello_quota_status_##i##_set_text, \
                 gsp_hello_quota_row_##i##_set_visible, gsp_hello_quota_track_##i##_set_visible, \
                 gsp_hello_quota_alert_##i##_set_visible, gsp_hello_quota_mark_##i##_set_visible, \
                 gsp_hello_quota_bar_##i##_set_value, gsp_hello_quota_hot_##i##_set_value, \
                 GSP_HELLO_OBJ_KEY_QUOTA_MARK_##i }
    ROW(0), ROW(1), ROW(2), ROW(3), ROW(4)
#undef ROW
};
_Static_assert(sizeof(rows) / sizeof(rows[0]) == QUOTA_PAGE_SIZE, "Check quota_layout.py");

static const char *provider(unsigned id)
{
    switch (id) {
    case APP_QUOTA_CODEX:    return "Codex";
    case APP_QUOTA_GEMINI:   return "Gemini";
    case APP_QUOTA_GROK:     return "Grok";
    case APP_QUOTA_DEEPSEEK: return "DeepSeek";
    default: return " ";
    }
}

static const char *countdown(const app_quota_row_t *q, char *buffer, size_t size)
{
    if (q->flags & APP_QUOTA_STALE) return "等待更新";
    const unsigned minutes = q->reset_minutes;
    if (minutes == UINT32_MAX)
        return q->provider == APP_QUOTA_DEEPSEEK && q->amount[0] ? "无固定重置周期" : "重置时间未知";
    if (!minutes) return "即将重置";
    if (minutes >= 1440)
        snprintf(buffer, size, "%u天%u时后重置", minutes / 1440, minutes / 60 % 24);
    else if (minutes >= 60)
        snprintf(buffer, size, "%u时%u分后重置", minutes / 60, minutes % 60);
    else
        snprintf(buffer, size, "%u分钟后重置", minutes);
    return buffer;
}

esp_gsp_err_t quota_view(esp_gsp_handle_t ui, app_hello_usage_state_t state,
                         const app_team_t *data, unsigned page)
{
    esp_gsp_err_t result = ESP_GSP_OK;
    /* Keep clearing all remaining fields even if one control rejects an update. */
#define SET(expr) do { esp_gsp_err_t e = (expr); if (e != ESP_GSP_OK) result = e; } while (0)
    const unsigned count = data && state == APP_HELLO_LOADED && data->quota_count <= APP_QUOTA_ROWS
                         ? data->quota_count : 0;
    const unsigned pages = (count + QUOTA_PAGE_SIZE - 1) / QUOTA_PAGE_SIZE;
    if (page >= pages) page = 0;
    const char *wait = "稍后自动重试";
    if (state == APP_HELLO_LOADING) wait = "正在读取额度";
    else if (state == APP_HELLO_LEGACY) wait = "请更新 Bridge 服务";
    else if (state == APP_HELLO_NO_SYNC || state == APP_HELLO_LOADED) wait = "暂无额度同步数据";
    char stamp[32], tip[96];
    if (count) snprintf(stamp, sizeof(stamp), "更新 %02u:%02u", data->hour, data->minute);
    SET(gsp_hello_quota_time_set_text(ui, count ? stamp : " "));
    SET(gsp_hello_quota_wait_set_text(ui, count ? " " : wait));

    bool has_line = false;
    for (unsigned i = 0; i < QUOTA_PAGE_SIZE; ++i) {
        const unsigned index = page * QUOTA_PAGE_SIZE + i;
        const app_quota_row_t *q = index < count ? &data->quotas[index] : NULL;
        const bool stale = q && (q->flags & APP_QUOTA_STALE);
        const bool percent = q && q->remaining <= 100;
        const bool line = percent && !stale && q->threshold <= 100;
        const bool fast = line && q->remaining < q->threshold;
        const bool low = percent && !stale && q->remaining < 20;
        has_line |= line;
        char name[64], value[32], reset[48];
        const char *status = " ";
        if (q) {
            snprintf(name, sizeof(name), "%s%s%s%s", provider(q->provider), q->label[0] ? " " : "",
                     q->label, q->provider == APP_QUOTA_GEMINI ? " (Antigravity)" : "");
            if (percent) snprintf(value, sizeof(value), "%u%%", q->remaining);
            else snprintf(value, sizeof(value), "%s", q->amount[0] ? q->amount : "--");
            if (stale) status = "同步延迟";
            else if (!percent) status = q->amount[0] ? "可用余额" : "暂未同步";
            else if (!q->remaining) status = "已耗尽";
            else if (fast && low) status = "偏快且偏低";
            else if (fast) status = "消耗偏快";
            else if (low) status = "额度偏低";
            else status = line ? "消耗正常" : "剩余额度";
        }
        SET(rows[i].name(ui, q ? name : " "));
        SET(rows[i].reset(ui, q ? countdown(q, reset, sizeof(reset)) : " "));
        SET(rows[i].value(ui, q ? value : " "));
        SET(rows[i].status(ui, status));
        SET(rows[i].bar(ui, percent && !fast && !low ? q->remaining : 0));
        SET(rows[i].hot(ui, fast || low ? q->remaining : 0));
        SET(rows[i].alert(ui, fast || low));
        SET(esp_gsp_component_set_position(ui, rows[i].marker, line ? 2 + 2 * q->threshold : 2, 2));
        SET(rows[i].mark(ui, line));
        SET(rows[i].track(ui, percent));
        SET(rows[i].row(ui, q != NULL));
    }
    if (pages > 1)
        snprintf(tip, sizeof(tip), "%s上下滑动 %u/%u", has_line ? "竖线为剩余时间占比 · " : "", page + 1, pages);
    else
        snprintf(tip, sizeof(tip), "%s", has_line ? "竖线为周期剩余时间占比 · 低于线消耗偏快" : " ");
    SET(gsp_hello_quota_hint_set_text(ui, tip));
#undef SET
    return result;
}
