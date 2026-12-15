// SPDX-License-Identifier: Apache-2.0
#pragma once
#include "app_hello.h"

enum { QUOTA_PAGE_SIZE = 5 };

/* GSP thread only. A NULL snapshot clears every figure and marker. */
esp_gsp_err_t quota_view(esp_gsp_handle_t ui, app_hello_usage_state_t state,
                         const app_team_t *data, unsigned page);
