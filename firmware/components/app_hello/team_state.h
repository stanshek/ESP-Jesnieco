// SPDX-License-Identifier: Apache-2.0
#pragma once
#include "team_view.h"

// Session data shared by the display and its poll callback under the UI lock.
typedef struct {
    app_team_t data;
    app_team_row_t previous[APP_TEAM_ROWS], complete_t3;
    app_hello_usage_state_t state;
    uint32_t ticket, checked_at, delay, banner_at, revision;
    team_cursor_t cursor;
    unsigned quota_page, batch_mask;
    uint64_t pending[APP_TEAM_ITEMS], in_flight, last_seen;
    unsigned pending_count;
    uint32_t generation;
    uint8_t alert, last_alert;
    bool dirty, unread, queued, showing;
    char message[64];
} team_state_t;

void team_reset(team_state_t *s, uint32_t now);
void team_update(team_state_t *s, app_hello_usage_state_t state, const app_team_t *data,
                 bool panel, uint32_t now);
void team_read(team_state_t *s);
bool team_tick(team_state_t *s, bool awake_home, uint32_t now);
void team_lights(const team_state_t *s, bool dark, uint32_t now, app_hello_lights_t *out);
