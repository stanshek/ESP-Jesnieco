// SPDX-License-Identifier: Apache-2.0
#pragma once

#include "esp_err.h"

/* Internal gate. A power-on default RTC value cannot authorize TLS. */
esp_err_t app_link_wait_clock(void);
