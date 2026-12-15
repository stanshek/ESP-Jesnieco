// SPDX-License-Identifier: Apache-2.0
#include "team_state.h"
#include <stdio.h>
#include <string.h>

enum { PANEL_POLL = 15000, HOME_POLL = 30000, LEGACY_POLL = 120000, BANNER = 6500, BATCH = 90000 };

void team_reset(team_state_t *s, uint32_t now)
{
    memset(s, 0, sizeof(*s));
    s->state = APP_HELLO_LOADING;
    s->checked_at = now;
    s->delay = 1000;
}

void team_read(team_state_t *s)
{
    s->unread = s->queued = s->showing = false;
}

static unsigned sum(const app_team_t *d, unsigned state)
{
    unsigned n = 0;
    for (unsigned i = 0; i < APP_TEAM_ROWS; ++i) {
        const app_team_row_t *r = &d->rows[i];
        n += state == APP_TEAM_WAITING ? r->waiting : state == APP_TEAM_RUNNING ? r->running :
             state == APP_TEAM_FAILED ? r->failed : r->done + r->fresh;
    }
    return n;
}

// Compare per source. Losing access is not a task outcome. Keep the last
// complete T3 baseline so a reconnect alone cannot replay a burst of alerts.
static unsigned changes(team_state_t *s, const app_team_t *data)
{
    unsigned mask = 0;
    for (unsigned i = 0; i < APP_TEAM_ROWS; ++i) {
        const app_team_row_t *r = &data->rows[i];
        if (r->state == APP_TEAM_UNAVAILABLE) continue;
        const app_team_row_t *p = &s->previous[i];
        bool complete = i == 3 && r->remote_online == r->remote_total && r->local_ready;
        if (complete && s->complete_t3.state &&
            (p->remote_online < p->remote_total || !p->local_ready)) p = &s->complete_t3;
        if (r->waiting > p->waiting || (r->waiting && r->waiting == p->waiting &&
            r->waiting_event && r->waiting_event != p->waiting_event)) mask |= 1u << APP_TEAM_WAITING;
        if (r->failed > p->failed) mask |= 1u << APP_TEAM_FAILED;
        if (r->done + r->fresh > p->done + p->fresh) mask |= 1u << APP_TEAM_DONE;
        if (r->running > p->running) mask |= 1u << APP_TEAM_RUNNING;
        if (complete) s->complete_t3 = *r;
        s->previous[i] = *r;
    }
    return mask;
}

static const unsigned priority[] = {APP_TEAM_WAITING, APP_TEAM_FAILED, APP_TEAM_DONE, APP_TEAM_RUNNING};

static void describe_batch(team_state_t *s, unsigned mask)
{
    const char *labels[] = {"待回应", "中断/失败", "待查看", "运行"};
    unsigned shown = 0;
    size_t used = 0;
    s->alert = 0;
    for (unsigned i = 0; i < 4 && shown < 2; ++i) {
        unsigned key = priority[i], n = sum(&s->data, key);
        if (!n || !(mask & (1u << key))) continue;
        if (!shown) s->alert = key;
        int written = snprintf(s->message + used, sizeof(s->message) - used,
                               "%s%s %u", shown ? " · " : "", labels[i], n);
        if (written < 0 || (size_t)written >= sizeof(s->message) - used) break;
        used += written;
        ++shown;
    }
    if (!shown) {
        team_read(s);
        return;
    }
    s->unread = true;
    s->queued = !s->showing;
    ++s->revision;
}

void team_update(team_state_t *s, app_hello_usage_state_t state, const app_team_t *data,
                 bool panel, uint32_t now)
{
    if (state == APP_HELLO_LOADED && !data) state = APP_HELLO_UNAVAILABLE;
    ++s->generation;
    if (s->in_flight && state == APP_HELLO_LOADED && s->pending_count &&
        s->pending[0] == s->in_flight) {
        --s->pending_count;
        memmove(s->pending, s->pending + 1, s->pending_count * sizeof(s->pending[0]));
        s->pending[s->pending_count] = 0;
    }
    s->in_flight = 0;
    s->ticket = 0;
    s->checked_at = now;
    s->delay = state == APP_HELLO_LEGACY ? LEGACY_POLL :
               state == APP_HELLO_LOADING ? 4000 : panel ? PANEL_POLL : HOME_POLL;
    s->dirty = true;
    s->state = state;
    if (state != APP_HELLO_LOADED) {
        memset(&s->data, 0, sizeof(s->data));
        s->cursor = (team_cursor_t){0};
        s->alert = s->quota_page = 0;
        s->message[0] = 0;
        team_read(s);
        return;
    }
    // Cold remote reads run off the device's request path. Check back once
    // without switching permanently disconnected machines to fast polling.
    if (!s->data.rows[3].remote_total && data->rows[3].remote_online < data->rows[3].remote_total)
        s->delay = 7500;
    if (s->pending_count) s->delay = 0;
    if (s->cursor.source && !(data->rows[s->cursor.source-1].flags & APP_TEAM_PRESENT))
        s->cursor = (team_cursor_t){.tab = TEAM_ASSISTANTS};
    unsigned increase = changes(s, data);
    bool changed = data->event != s->data.event;
    s->data = *data;
    if (panel || !data->event) {
        team_read(s);
    } else if (changed) {
        // Retain unresolved items, even if another source finishes work.
        if (s->unread) s->batch_mask |= increase;
        else s->batch_mask = increase;
        if (increase || s->unread) {
            bool queued = s->queued;
            describe_batch(s, s->batch_mask);
            if (!increase && !queued) s->queued = false;
        }
    }
}

bool team_tick(team_state_t *s, bool awake_home, uint32_t now)
{
    if (s->showing && now - s->banner_at >= BANNER) s->showing = false;
    if (!awake_home || !s->unread) return false;
    // Show once on return from sleep, never on repeated presence detections.
    // Escalation may interrupt a quieter batch. Otherwise fold for 90 s.
    bool urgent = (s->alert == APP_TEAM_WAITING && s->last_alert != APP_TEAM_WAITING) ||
                  (s->alert == APP_TEAM_FAILED && s->last_alert != APP_TEAM_FAILED &&
                   s->last_alert != APP_TEAM_WAITING);
    if (s->queued && (!s->last_alert || urgent || now - s->banner_at >= BATCH)) {
        s->banner_at = now;
        s->showing = true;
        s->queued = false;
    }
    if (s->showing) s->last_alert = s->alert;
    return s->showing;
}

void team_lights(const team_state_t *s, bool dark, uint32_t now, app_hello_lights_t *out)
{
    if (s->state != APP_HELLO_LOADED) return;
    unsigned phase = (now / 60) % 48;
    unsigned p = (8 + (phase < 24 ? phase : 48 - phase)) / (dark ? 4 : 1);
    unsigned state = s->showing ? s->alert :
                     sum(&s->data, APP_TEAM_WAITING) ? APP_TEAM_WAITING :
                     s->unread && s->alert == APP_TEAM_FAILED ? APP_TEAM_FAILED :
                     sum(&s->data, APP_TEAM_RUNNING) ? APP_TEAM_RUNNING : 0;
    if (!state) return;
    // Leave the pad indicators available to the interaction board.
    for (unsigned i = 0; i < 4; ++i) {
        uint8_t *led = out->rgb[i];
        led[0] = state == APP_TEAM_FAILED || state == APP_TEAM_WAITING ? p : 0;
        led[1] = state == APP_TEAM_WAITING ? p / 2 : state == APP_TEAM_DONE ? p :
                 state == APP_TEAM_RUNNING ? p / 3 : 0;
        led[2] = state == APP_TEAM_RUNNING ? p : state == APP_TEAM_DONE ? p / 4 : 0;
    }
}
