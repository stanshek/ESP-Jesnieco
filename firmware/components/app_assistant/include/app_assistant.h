// SPDX-License-Identifier: Apache-2.0
#pragma once
#include "app_hello.h"
#include "esp_err.h"

/** Start the device-lifetime button/voice worker after display and Iris. */
esp_err_t app_assistant_start(app_hello_handle_t ui);
