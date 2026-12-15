// SPDX-License-Identifier: Apache-2.0
#pragma once

#include "app_hello.h"
#include "esp_err.h"

#ifdef __cplusplus
extern "C" {
#endif

/** Start optional board discovery once at boot. The UI must live until reboot.
 * ESP_OK means the task started. Hardware absence is handled asynchronously. */
esp_err_t app_interaction_start(app_hello_handle_t ui);

#ifdef __cplusplus
}
#endif
