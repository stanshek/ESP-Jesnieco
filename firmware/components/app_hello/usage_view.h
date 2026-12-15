// SPDX-License-Identifier: Apache-2.0
#pragma once
#include "app_hello.h"

/* GSP thread only. A NULL snapshot clears the rendered numbers and bars. */
esp_gsp_err_t usage_view(esp_gsp_handle_t ui, app_hello_usage_state_t state, const app_usage_t *data);
