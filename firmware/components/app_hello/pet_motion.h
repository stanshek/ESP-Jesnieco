// SPDX-License-Identifier: Apache-2.0
#pragma once

#include <stdbool.h>
#include <stdint.h>

typedef struct {
    int row, frame; /* Zero-based Jesnieco atlas indices. */
    int dx;         /* Screen pixels, -46 to +46. */
} pet_pose_t;

/* Zero-initialize once. One UI dispatch context owns the clock and touch state. */
typedef struct {
    uint32_t start, contact_at, offset_at;
    int mode, row, offset, x, y;
    unsigned contact;
    bool enabled, tap;
} pet_motion_t;

/* -1 disables and clears motion, 0 enables interaction, 1..8 force a loop. */
void pet_mode(pet_motion_t *pet, int row, uint32_t now);

enum { PET_STROKE_PX = 16 };

/* Only tap candidates and vertical strokes reach the companion. */
void pet_touch(pet_motion_t *pet, int x, int y, bool pressed, uint32_t now);

/* Revoke pending taps and holds when navigation or a new view takes over. */
void pet_cancel_touch(pet_motion_t *pet);

/* Play a local pad response or move in and nod. Never preempt a forced row. */
void pet_react(pet_motion_t *pet, bool jump, bool approach, uint32_t now);

/* All timed calls use the same wrapping monotonic millisecond clock. */
pet_pose_t pet_pose(pet_motion_t *pet, uint32_t now);
