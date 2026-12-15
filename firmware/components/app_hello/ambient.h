// SPDX-License-Identifier: Apache-2.0
#pragma once

#include "app_hello.h"

/* This state belongs to the UI thread. Only the sample and the LED frame
 * cross the mailbox. There is deliberately no command or session channel. */
typedef enum {
    AMBIENT_OFF, AMBIENT_HOME, AMBIENT_PANEL, AMBIENT_RECORD, AMBIENT_THINK,
    AMBIENT_SPEAK, AMBIENT_REPLY, AMBIENT_REVIEW, AMBIENT_ERROR
} ambient_mode_t;
typedef enum { NO_REACTION, GREET, WAVE_ONCE, JUMP_ONCE } reaction_t;

typedef struct {
    ambient_mode_t mode;
    uint32_t activity_at, mode_at, reaction_at, light_at;
    uint8_t raw, stable;
    bool dark, asleep, changing_light;
    reaction_t effect;
} ambient_t;

/* Once per dispatch. Fresh marks a new sensor sample, not a new UI tick.
 * Screen input always takes priority. Times use wrapping monotonic ms. */
reaction_t ambient_step(ambient_t *state, ambient_mode_t mode,
                        const app_hello_environment_t *input, bool fresh,
                        bool screen, uint32_t now, app_hello_lights_t *out);
