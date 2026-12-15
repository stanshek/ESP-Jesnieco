// SPDX-License-Identifier: Apache-2.0
#pragma once

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/** Lookup a zero-based animation row and frame. QOI data is immutable for the
 * application lifetime. Out-of-range requests return NULL, 0 and 0 respectively.
 * Any output may be NULL. See pet_data/README.md for the frame layout. */
void pet_frame_get(unsigned row, unsigned frame, const void **bytes, size_t *size, uint32_t *key);

#ifdef __cplusplus
}
#endif
