// SPDX-License-Identifier: Apache-2.0
// Modified for the Jesnieco source distribution. See the repository NOTICE.
#include "usage_view.h"
#include "bundle_gsp.h"
#include <stdio.h>
#include <string.h>

typedef esp_gsp_err_t (*text_fn)(esp_gsp_handle_t, const char *);
typedef esp_gsp_err_t (*bar_fn)(esp_gsp_handle_t, int32_t);
typedef esp_gsp_err_t (*show_fn)(esp_gsp_handle_t, bool);

static const struct { text_fn name; bar_fn bar; } days[] = {
#define DAY(i) {gsp_hello_day_name_##i##_set_text, gsp_hello_day_bar_##i##_set_value}
    DAY(0), DAY(1), DAY(2), DAY(3), DAY(4), DAY(5), DAY(6)
#undef DAY
};
static const struct { text_fn name, amount; bar_fn bar; show_fn show; } rows[] = {
#define TOOL(i) {gsp_hello_tool_name_##i##_set_text, gsp_hello_tool_value_##i##_set_text, \
                 gsp_hello_tool_bar_##i##_set_value, gsp_hello_tool_row_##i##_set_visible}
    TOOL(0), TOOL(1), TOOL(2)
#undef TOOL
};

/* Show up to three significant digits. Promote 999.5K to 1M, never 1000K. */
static const char *compact(char *s, size_t capacity, uint64_t count)
{
    static const char units[] = " KMBTPE";
    if (count < 1000) {
        snprintf(s, capacity, "%u", (unsigned)count);
        return s;
    }
    uint64_t scale = 1000;
    unsigned unit = 1;
    while (count / scale >= 1000) {
        scale *= 1000;
        ++unit;
    }
    unsigned hundredths = (unsigned)(count / (scale / 100));
    unsigned digit = (unsigned)(count / (scale / 1000) % 10);
    if (hundredths >= 99950) {
        ++unit;
        hundredths = 100;
    } else if (hundredths >= 10000) {
        hundredths = ((hundredths + 50) / 100) * 100;
    } else if (hundredths >= 1000) {
        hundredths = ((hundredths + 5) / 10) * 10;
    } else if (digit >= 5) {
        ++hundredths;
    }
    unsigned whole = hundredths / 100, frac = hundredths % 100;
    if (frac % 10) snprintf(s, capacity, "%u.%02u%c", whole, frac, units[unit]);
    else if (frac) snprintf(s, capacity, "%u.%u%c", whole, frac / 10, units[unit]);
    else snprintf(s, capacity, "%u%c", whole, units[unit]);
    return s;
}

static int percent(uint64_t value, uint64_t maximum)
{
    if (!value || !maximum) return 0;
    int level = (int)(100.0 * (double)value / (double)maximum + 0.5);
    return level ? level : 1;
}

esp_gsp_err_t usage_view(esp_gsp_handle_t ui, app_hello_usage_state_t state, const app_usage_t *data)
{
    static const char *const weekdays[] = {"一", "二", "三", "四", "五", "六", "日"};
    esp_gsp_err_t result = ESP_GSP_OK;
    /* Finish hiding sensitive fields even when an individual setter fails. */
#define SET(expr) do { esp_gsp_err_t err = (expr); if (err != ESP_GSP_OK) result = err; } while (0)
    char value[32];
    const uint64_t today = data ? data->days[6] : 0;
    uint64_t sum = 0, peak = 0;
    if (!data) SET(gsp_hello_usage_data_set_visible(ui, false));
    const char *title = "暂时无法获取用量", *hint = "稍后自动重试 · 右滑返回";
    if (state == APP_HELLO_LOADING) {
        title = "正在读取同步数据";
        hint = "左滑看订阅额度 · 右滑回主页";
    } else if (state == APP_HELLO_NO_SYNC) {
        title = "暂无今日同步数据";
        hint = "请检查 Token Monitor 和 iCloud";
    } else if (state == APP_HELLO_LEGACY) {
        title = "请更新 Bridge 服务";
        hint = "左滑看订阅额度 · 右滑回主页";
    }
    SET(gsp_hello_usage_wait_set_text(ui, data ? " " : title));
    SET(gsp_hello_usage_tip_set_text(ui, data ? " " : hint));
    if (data) snprintf(value, sizeof(value), "%u/%u 台", data->active, data->expected);
    SET(gsp_hello_usage_devices_set_text(ui, data ? value : " "));
    SET(gsp_hello_usage_total_set_text(ui, data ? compact(value, sizeof(value), today) : " "));
    if (data) snprintf(value, sizeof(value), "最新 %02u:%02u", data->hour, data->minute);
    SET(gsp_hello_usage_time_set_text(ui, data ? value : " "));
    static const char *const notes[] = {
        "多机汇总", "统计不全", "同步延迟", "同步延迟 · 缺数据",
        "部分工具缺失", "统计不全", "同步延迟 · 缺工具", "同步延迟 · 缺数据"
    };
    SET(gsp_hello_usage_note_set_text(ui, data ? notes[data->flags & 7] : " "));
    SET(gsp_hello_usage_empty_set_text(ui, data && !today ? "今日暂无用量记录" : " "));
    for (unsigned i = 0; i < APP_USAGE_ROWS; ++i) {
        uint64_t count = data ? data->counts[i] : 0;
        const char *name = count ? data->names[i] : " ";
        SET(rows[i].name(ui, !strcmp(name, "Other") ? "其他" : name));
        SET(rows[i].bar(ui, percent(count, today)));
        SET(rows[i].amount(ui, count ? compact(value, sizeof(value), count) : " "));
        SET(rows[i].show(ui, count != 0));
    }
    if (data) {
        for (unsigned i = 0; i < APP_USAGE_DAYS; ++i) {
            sum += data->days[i];
            if (data->days[i] > peak) peak = data->days[i];
        }
    }
    SET(gsp_hello_usage_week_set_text(ui, data ? compact(value, sizeof(value), sum) : " "));
    for (unsigned i = 0; i < APP_USAGE_DAYS; ++i) {
        SET(days[i].name(ui, !data ? " " : i == 6 ? "今" : weekdays[(data->weekday + i + 1) % 7]));
        SET(days[i].bar(ui, data ? percent(data->days[i], peak) : 0));
    }
    if (data) SET(gsp_hello_usage_data_set_visible(ui, result == ESP_GSP_OK));
#undef SET
    return result;
}
