// SPDX-License-Identifier: Apache-2.0
#include "app_usage.h"
#include <string.h>

static uint64_t read_count(const uint8_t *wire)
{
    uint64_t value = 0;
    for (unsigned i = 0; i < 8; ++i) value |= (uint64_t)wire[i] << (8 * i);
    return value;
}

bool app_usage_decode(const uint8_t *wire, size_t size, app_usage_t *out)
{
    if (!out) return false;
    memset(out, 0, sizeof(*out));
    if (!wire || size != APP_USAGE_BYTES || memcmp(wire, "TOK2", 4) ||
        (wire[4] & ~(APP_USAGE_PARTIAL | APP_USAGE_STALE | APP_USAGE_TOOL_GAP)) ||
        wire[5] > 6 || wire[6] > 23 || wire[7] > 59) return false;
    out->flags = wire[4];
    out->weekday = wire[5];
    out->hour = wire[6];
    out->minute = wire[7];
    wire += 8;
    uint64_t week = 0;
    for (unsigned i = 0; i < APP_USAGE_DAYS; ++i, wire += 8) {
        out->days[i] = read_count(wire);
        if (UINT64_MAX - week < out->days[i]) goto invalid;
        week += out->days[i];
    }
    uint64_t left = out->days[APP_USAGE_DAYS - 1];
    for (unsigned i = 0; i < APP_USAGE_ROWS; ++i, wire += 8) {
        out->counts[i] = read_count(wire);
        if (out->counts[i] > left) goto invalid;
        left -= out->counts[i];
    }
    if (left) goto invalid;
    for (unsigned i = 0; i < APP_USAGE_ROWS; ++i, wire += APP_USAGE_NAME) {
        if (!!wire[0] != !!out->counts[i]) goto invalid;
        for (unsigned j = 0; j < APP_USAGE_NAME; ++j) {
            uint8_t c = wire[j];
            if (!c) continue;
            if ((j && !wire[j - 1]) || !((c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') ||
                                         (c >= '0' && c <= '9') || c == '-')) goto invalid;
            out->names[i][j] = (char)c;
        }
    }
    out->active = wire[0];
    out->expected = wire[1];
    if (!out->active || out->active > out->expected) goto invalid;
    if (out->active < out->expected || out->active < 2) out->flags |= APP_USAGE_PARTIAL;
    return true;
invalid:
    memset(out, 0, sizeof(*out));
    return false;
}

static uint16_t read_u16(const uint8_t *wire)
{
    return (uint16_t)wire[0] | (uint16_t)wire[1] << 8;
}

static uint32_t read_u32(const uint8_t *wire)
{
    return read_u16(wire) | (uint32_t)read_u16(wire + 2) << 16;
}

enum { TEAM_HEADER = 12, TEAM_ROW = 28, TEAM_ITEM = 76, QUOTA_ROW = 44, T3_SOURCE = 3 };
_Static_assert(TEAM_HEADER + APP_TEAM_ROWS * TEAM_ROW + APP_TEAM_ITEMS * TEAM_ITEM +
               APP_QUOTA_ROWS * QUOTA_ROW == APP_TEAM_BYTES, "AIC3 frame size");

static bool all_zero(const uint8_t *p, size_t size)
{
    for (size_t i = 0; i < size; ++i) if (p[i]) return false;
    return true;
}

/* Text slots contain one printable UTF-8 line followed by zero padding.
 * The extra byte in each destination was zeroed by the caller. */
static bool read_label(char *out, const uint8_t *wire, size_t size)
{
    size_t i = 0;
    while (i < size && wire[i]) {
        uint8_t c = wire[i++];
        if (c < 0x20 || c == 0x7f) return false;
        if (c < 0x80) continue;
        if (c < 0xc2 || c > 0xf4) return false;
        unsigned more = c < 0xe0 ? 1 : c < 0xf0 ? 2 : 3;
        if (size - i < more || (c == 0xc2 && wire[i] < 0xa0) ||
            (c == 0xe0 && wire[i] < 0xa0) || (c == 0xed && wire[i] >= 0xa0) ||
            (c == 0xf0 && wire[i] < 0x90) || (c == 0xf4 && wire[i] >= 0x90)) return false;
        while (more--) if ((wire[i++] & 0xc0) != 0x80) return false;
    }
    if (!all_zero(wire + i, size - i)) return false;
    memcpy(out, wire, i);
    return true;
}

static bool read_agent(app_team_row_t *row, const uint8_t *wire, unsigned source)
{
    if (!(wire[15] & APP_TEAM_PRESENT)) return all_zero(wire, TEAM_ROW);
    row->state = wire[0];
    row->kind = wire[1];
    row->running = read_u16(wire + 2);
    row->waiting = read_u16(wire + 4);
    row->failed = read_u16(wire + 6);
    row->done = read_u16(wire + 8);
    row->age = read_u16(wire + 10);
    row->remote_total = wire[12];
    row->remote_online = wire[13];
    row->local_ready = wire[14];
    row->flags = wire[15];
    row->waiting_event = read_u32(wire + 16);
    row->approval = read_u16(wire + 20);
    row->interrupted = read_u16(wire + 22);
    row->fresh = read_u16(wire + 24);
    if (row->state > APP_TEAM_DONE || row->kind > APP_TEAM_KIND_CODE || read_u16(wire + 26) ||
        (row->flags & ~(APP_TEAM_PRESENT | APP_TEAM_OPEN | APP_TEAM_PROCESS)) ||
        ((row->flags & APP_TEAM_OPEN) && !(row->flags & APP_TEAM_PROCESS)) ||
        row->running > 999 || row->waiting > 999 || row->failed > 999 || row->done > 999 ||
        row->fresh > 999 || row->approval > row->waiting || row->interrupted > row->failed ||
        (!row->waiting && row->waiting_event)) return false;
    if (source == T3_SOURCE) {
        bool connected = row->remote_online || row->local_ready;
        if (row->remote_online > row->remote_total || row->local_ready > 1 ||
            connected != (row->state != APP_TEAM_UNAVAILABLE)) return false;
    } else if (row->remote_total || row->remote_online || row->local_ready) {
        return false;
    }
    if (row->state <= APP_TEAM_IDLE) {
        return !row->kind && !row->age && !row->running && !row->waiting && !row->failed &&
               !row->done && !row->fresh;
    }
    const uint16_t counts[] = {row->running, row->waiting, row->failed, row->done + row->fresh};
    return counts[row->state - APP_TEAM_RUNNING] != 0;
}

static bool read_item(app_team_t *out, const uint8_t *wire, unsigned index)
{
    app_team_item_t *item = &out->items[index];
    item->id = read_count(wire);
    item->source = wire[8];
    item->type = wire[9];
    item->age = read_u16(wire + 10);
    if (!item->id || item->source >= APP_TEAM_ROWS ||
        item->type < APP_ITEM_APPROVAL || item->type > APP_ITEM_RUNNING) return false;
    const app_team_row_t *r = &out->rows[item->source];
    const uint16_t counts[] = {0, r->approval, r->waiting - r->approval, r->interrupted,
                               r->failed - r->interrupted, r->done, r->fresh, r->running};
    unsigned count = 1;
    for (unsigned j = 0; j < index; ++j) {
        const app_team_item_t *p = &out->items[j];
        if (item->id == p->id) return false;
        if (item->source == p->source && item->type == p->type) ++count;
    }
    return count <= counts[item->type] && read_label(item->title, wire + 12, APP_TEAM_TITLE);
}

static bool read_quota(app_quota_row_t *row, const uint8_t *wire)
{
    row->provider = wire[0];
    row->remaining = wire[1];
    row->threshold = wire[2];
    row->flags = wire[3];
    row->reset_minutes = read_u32(wire + 4);
    return row->provider >= APP_QUOTA_CODEX && row->provider <= APP_QUOTA_DEEPSEEK &&
           (row->remaining <= 100 || row->remaining == APP_QUOTA_UNKNOWN) &&
           (row->threshold <= 100 || row->threshold == APP_QUOTA_UNKNOWN) &&
           !(row->flags & ~APP_QUOTA_STALE) &&
           read_label(row->label, wire + 8, APP_QUOTA_LABEL) &&
           read_label(row->amount, wire + 8 + APP_QUOTA_LABEL, APP_QUOTA_AMOUNT);
}

bool app_team_decode(const uint8_t *wire, size_t size, app_team_t *out)
{
    if (!out) return false;
    memset(out, 0, sizeof(*out));
    if (!wire || size != APP_TEAM_BYTES || memcmp(wire, "AIC3", 4) ||
        wire[4] > 23 || wire[5] > 59 || wire[6] > APP_TEAM_ITEMS || wire[7] > APP_QUOTA_ROWS) {
        return false;
    }
    /* Decode in the worker's job buffer to keep the multi-KiB snapshot off the stack. */
    out->hour = wire[4];
    out->minute = wire[5];
    out->item_count = wire[6];
    out->quota_count = wire[7];
    out->event = read_u32(wire + 8);
    wire += TEAM_HEADER;
    for (unsigned i = 0; i < APP_TEAM_ROWS; ++i, wire += TEAM_ROW) {
        if (!read_agent(&out->rows[i], wire, i)) goto invalid;
    }
    for (unsigned i = 0; i < APP_TEAM_ITEMS; ++i, wire += TEAM_ITEM) {
        if (i < out->item_count ? !read_item(out, wire, i) : !all_zero(wire, TEAM_ITEM)) goto invalid;
    }
    for (unsigned i = 0; i < APP_QUOTA_ROWS; ++i, wire += QUOTA_ROW) {
        if (i < out->quota_count ? !read_quota(&out->quotas[i], wire) : !all_zero(wire, QUOTA_ROW)) {
            goto invalid;
        }
    }
    return true;
invalid:
    memset(out, 0, sizeof(*out));
    return false;
}
