// SPDX-License-Identifier: Apache-2.0
#pragma once
#include "app_hello.h"

enum { TEAM_AUTO, TEAM_ACTIONS, TEAM_INBOX, TEAM_ASSISTANTS };

/* Zero starts on actionable items, then unread items, then installed sources.
 * Keep a copy of the selected item so a refresh cannot change its identity. */
typedef struct {
    app_team_item_t detail;
    unsigned tab, page, source, assistants_page; /* source is one-based, 0 = all */
} team_cursor_t;

bool team_cursor_tap(team_cursor_t *cursor, const app_team_t *data,
                     int x0, int y0, int x1, int y1);
bool team_cursor_scroll(team_cursor_t *cursor, const app_team_t *data, int dy);

/* GSP thread only. NULL data or a non-loaded state clears every field. */
esp_gsp_err_t team_view(esp_gsp_handle_t ui, app_hello_usage_state_t state,
                        const app_team_t *data, const team_cursor_t *cursor);
