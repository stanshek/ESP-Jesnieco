// SPDX-License-Identifier: Apache-2.0

#include "pet_motion.h"

#include <stdlib.h>

enum {
    IDLE, RIGHT, LEFT, WAVE, JUMP, FAILED, WAIT, RUN, REVIEW, ROWS,
    MAX_FRAMES = 8, MAX_OFFSET = 46,
    MOVE_PX = 5, DOUBLE_PX = 48,
    TAP_MS = 300, DOUBLE_MS = 340, HOLD_MS = 700,
    STILL_MS = 460, RETURN_MS = 380, LOST_MS = 3000,
};
enum { UP, OUTSIDE, FIRST, SECOND, HOLD, STROKE };

/* Original Jesnieco frame durations. Padding cells are never rendered. */
static const uint16_t delays[ROWS][MAX_FRAMES] = {
    [IDLE]   = {280, 110, 110, 140, 140, 320},
    [RIGHT]  = {120, 120, 120, 120, 120, 120, 120, 220},
    [LEFT]   = {120, 120, 120, 120, 120, 120, 120, 220},
    [WAVE]   = {140, 140, 140, 280},
    [JUMP]   = {140, 140, 140, 140, 280},
    [FAILED] = {140, 140, 140, 140, 140, 140, 140, 240},
    [WAIT]   = {150, 150, 150, 150, 150, 260},
    [RUN]    = {120, 120, 120, 120, 120, 220},
    [REVIEW] = {150, 150, 150, 150, 150, 280},
};

static uint32_t period(int row)
{
    uint32_t total = 0;
    for (int i = 0; i < MAX_FRAMES; i++) {
        total += delays[row][i];
    }
    return total;
}

static pet_pose_t sample(int row, uint32_t elapsed, int dx)
{
    elapsed %= period(row);
    int frame = 0;
    while (elapsed >= delays[row][frame]) {
        elapsed -= delays[row][frame++];
    }
    return (pet_pose_t){row, frame, dx};
}

void pet_mode(pet_motion_t *pet, int row, uint32_t now)
{
    if (pet->enabled && pet->mode == row) {
        return;
    }
    *pet = (pet_motion_t){.mode = row, .start = now, .enabled = row >= 0 && row < ROWS};
}

static const struct {
    uint16_t pause;
    int row;
} actions[] = {{9200, WAVE}, {11500, RIGHT}, {9900, JUMP}, {12200, LEFT}};

static bool horizontal(int row)
{
    return row == RIGHT || row == LEFT;
}

/* Derive the whole idle sequence from elapsed time, even after a slow redraw. */
static pet_pose_t idle_pose(uint32_t t)
{
    uint32_t cycle = 0;
    unsigned count = sizeof(actions) / sizeof(actions[0]);
    for (unsigned i = 0; i < count; i++) {
        int row = actions[i].row;
        cycle += actions[i].pause + (horizontal(row) ? 2u : 1u) * period(row);
    }
    t %= cycle;
    for (unsigned i = 0; i < count; i++) {
        if (t < actions[i].pause) {
            return sample(IDLE, t, 0);
        }
        t -= actions[i].pause;
        int row = actions[i].row;
        uint32_t length = period(row);
        if (horizontal(row)) {
            if (t < 2 * length) {
                bool back = t >= length;
                int distance = (int)(back ? 2 * length - t : t);
                int dx = distance * (row == RIGHT ? MAX_OFFSET : -MAX_OFFSET) / (int)length;
                int reverse = row == RIGHT ? LEFT : RIGHT;
                return sample(back ? reverse : row, t, dx);
            }
            length *= 2;
        } else if (t < length) {
            return sample(row, t, 0);
        }
        t -= length;
    }
    return sample(IDLE, 0, 0);
}

/* Ease back when a tap or vertical stroke interrupts an idle run. */
static int offset(pet_motion_t *pet, uint32_t now)
{
    uint32_t t = now - pet->offset_at;
    if (pet->contact == STROKE) {
        t = t > STILL_MS ? t - STILL_MS : 0;
    }
    if (t >= RETURN_MS) {
        pet->offset = 0;
        return 0;
    }
    int left = RETURN_MS - (int)t;
    return pet->offset * left * left / (RETURN_MS * RETURN_MS);
}

pet_pose_t pet_pose(pet_motion_t *pet, uint32_t now)
{
    if (!pet->enabled) {
        return (pet_pose_t){0};
    }
    if (pet->mode != IDLE) {
        return sample(pet->mode, now - pet->start, 0);
    }

    uint32_t quiet = now - pet->contact_at;
    if ((pet->contact == FIRST || pet->contact == SECOND) && quiet >= HOLD_MS) {
        pet->contact = HOLD;
        pet->row = JUMP;
        pet->start = pet->contact_at + HOLD_MS;
    }
    if (quiet > DOUBLE_MS) {
        pet->tap = false;
    }
    if (quiet >= LOST_MS) {
        pet->contact = UP;
    }
    int dx = offset(pet, now);
    if (pet->row == RIGHT) {
        uint32_t t = now - pet->start;
        uint32_t length = period(RIGHT);
        if (t < length) {
            return sample(RIGHT, t, -MAX_OFFSET + (int)t * MAX_OFFSET / (int)length);
        }
        pet->row = WAVE;
        pet->start += length;
    }
    if (pet->row != IDLE) {
        uint32_t t = now - pet->start;
        uint32_t length = period(pet->row);
        if (t >= length && pet->contact == STROKE && quiet < STILL_MS) {
            t %= length;
            pet->start = now - t;
        }
        if (t < length) {
            return sample(pet->row, t, dx);
        }
        pet->row = IDLE;
        pet->start += length;
    }
    pet_pose_t pose = idle_pose(now - pet->start);
    if (dx) {
        pose.dx = dx;
    }
    return pose;
}

void pet_cancel_touch(pet_motion_t *pet)
{
    pet->contact = UP;
    pet->tap = false;
}

void pet_react(pet_motion_t *pet, bool jump, bool approach, uint32_t now)
{
    if (!pet->enabled || pet->mode != IDLE) return;
    int dx = approach ? 0 : pet_pose(pet, now).dx;
    pet_cancel_touch(pet);
    pet->row = approach ? RIGHT : jump ? JUMP : WAVE;
    pet->start = pet->offset_at = now;
    pet->offset = dx;
}

static void vertical_stroke(pet_motion_t *pet, int y, int dx, uint32_t now)
{
    int threshold = pet->contact == STROKE ? MOVE_PX : PET_STROKE_PX;
    if (abs(y - pet->y) < threshold) return;
    if (pet->row != JUMP) {
        pet->start = now;
        pet->row = JUMP;
    }
    pet->contact = STROKE;
    pet->y = y;
    pet->contact_at = now;
    pet->offset = dx;
    pet->offset_at = now;
}

void pet_touch(pet_motion_t *pet, int x, int y, bool pressed, uint32_t now)
{
    if (!pet->enabled || pet->mode != IDLE) {
        return;
    }
    bool inside = x >= 52 && x <= 428 && y >= 65 && y <= 394;
    if (!pressed && pet->contact == UP) {
        return;
    }
    int dx = pet_pose(pet, now).dx;
    if (pet->contact == OUTSIDE || (pet->contact == UP && !inside)) {
        pet->contact = pressed ? OUTSIDE : UP;
        pet->contact_at = now;
        pet->tap = false;
        return;
    }
    if (pet->contact == UP) {
        if (!pressed) {
            return;
        }
        bool twice = pet->tap && abs(x - pet->x) <= DOUBLE_PX && abs(y - pet->y) <= DOUBLE_PX;
        pet->contact = twice ? SECOND : FIRST;
        pet->tap = false;
        pet->x = x;
        pet->y = y;
        pet->contact_at = now;
        return;
    }
    if (inside) {
        vertical_stroke(pet, y, dx, now);
    }
    if (!pressed || !inside) {
        /* A press is only a candidate until the panel recognizer releases it. */
        if (!pressed && (pet->contact == FIRST || pet->contact == SECOND)) {
            pet->row = pet->contact == SECOND ? JUMP : WAVE;
            pet->start = now;
        }
        pet->tap = !pressed && pet->contact == FIRST && now - pet->contact_at <= TAP_MS;
        pet->offset = dx;
        pet->offset_at = pet->contact_at = now;
        pet->contact = pressed ? OUTSIDE : UP;
    }
}
