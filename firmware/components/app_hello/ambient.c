// SPDX-License-Identifier: Apache-2.0
#include "ambient.h"

enum {
    MOTION = 1, UPPER = 2, LOWER = 4,
    DARK_BELOW = 12, BRIGHT_ABOVE = 22, LIGHT_SETTLE_MS = 1500,
    DARK_IDLE_MS = 12000, IDLE_MS = 120000, RETURN_MS = 45000,
    EFFECT_MS = 900, REPLY_MS = 2500
};

/* Confirm each input independently on two consecutive board samples.
 * Seed held pads when entering a page, so a press never crosses views. */
static unsigned rising_edges(ambient_t *s, const app_hello_environment_t *in, bool seed)
{
    uint8_t bits = (in->motion ? MOTION : 0) | (in->upper ? UPPER : 0) |
                   (in->lower ? LOWER : 0);
    if (seed) s->stable = bits;
    unsigned rising = bits & s->raw & ~s->stable;
    s->stable = (s->stable & (bits | s->raw)) | (bits & s->raw);
    s->raw = bits;
    return rising;
}

/* Hysteresis and a dwell timer reject passing shadows. Never interpret a
 * relative ADC percentage as lux, or the absence of motion as authentication. */
static bool light_transition(ambient_t *s, uint8_t level, uint32_t now)
{
    bool change = s->dark ? level >= BRIGHT_ABOVE : level <= DARK_BELOW;
    if (change && !s->changing_light) s->light_at = now;
    s->changing_light = change;
    if (!change || now - s->light_at < LIGHT_SETTLE_MS) return false;
    s->changing_light = false;
    s->dark = !s->dark;
    return !s->dark;
}

static void rgb(uint8_t led[3], unsigned r, unsigned g, unsigned b, bool dark)
{
    unsigned divisor = dark ? 4 : 1;
    led[0] = (uint8_t)(r / divisor);
    led[1] = (uint8_t)(g / divisor);
    led[2] = (uint8_t)(b / divisor);
}

static void lights(const ambient_t *s, uint32_t now, app_hello_lights_t *out)
{
    if (s->asleep) return;
    uint32_t t = now - s->mode_at;
    unsigned phase = (t / 60u) % 48u;
    unsigned pulse = 8u + (phase < 24 ? phase : 48u - phase);
    for (unsigned i = 0; i < 6; ++i) {
        uint8_t *led = out->rgb[i];
        bool low = s->dark;
        switch (s->mode) {
        case AMBIENT_RECORD:
            rgb(led, 0, pulse, pulse, low);
            break;
        case AMBIENT_THINK:
            rgb(led, 1, pulse / 2, pulse, low);
            break;
        case AMBIENT_SPEAK: {
            unsigned power = i == (t / 135u) % 4u ? 36 : 8;
            rgb(led, power * 2 / 3, power / 4, power, low);
            break;
        }
        case AMBIENT_REVIEW:
            rgb(led, pulse, pulse / 2, 0, low);
            break;
        case AMBIENT_REPLY:
            if (t < REPLY_MS) rgb(led, 0, 22, 9, low);
            break;
        case AMBIENT_ERROR:
            rgb(led, pulse, 1, 0, low);
            break;
        case AMBIENT_HOME:
        case AMBIENT_PANEL:
            if (s->effect == GREET) rgb(led, 30, 16, 6, low);
            else if (s->effect == WAVE_ONCE && i != 5) rgb(led, 32, 7, 12, low);
            else if (s->effect == JUMP_ONCE && i != 4) rgb(led, 3, 25, 22, low);
            else if (i < 4) rgb(led, 8, 5, 3, low);
            break;
        case AMBIENT_OFF:
            break;
        }
    }
}

reaction_t ambient_step(ambient_t *s, ambient_mode_t mode, const app_hello_environment_t *in,
                        bool fresh, bool screen, uint32_t now, app_hello_lights_t *out)
{
    *out = (app_hello_lights_t){0};
    if (!in->present || mode == AMBIENT_OFF) {
        *s = (ambient_t){0};
        return NO_REACTION;
    }

    bool entered = mode != s->mode;
    if (entered) {
        s->mode = mode;
        s->mode_at = s->activity_at = now;
        s->asleep = false;
        s->effect = NO_REACTION;
    }
    unsigned rise = fresh || entered ? rising_edges(s, in, entered) : 0;
    bool brightened = fresh && light_transition(s, in->light, now);
    reaction_t reaction = NO_REACTION;
    if (mode == AMBIENT_HOME) {
        uint32_t quiet = now - s->activity_at;
        if (!screen) {
            if (rise & LOWER) reaction = JUMP_ONCE;
            else if (rise & UPPER) reaction = WAVE_ONCE;
            else if (((rise & MOTION) && (s->asleep || quiet >= RETURN_MS)) ||
                     (s->asleep && brightened)) reaction = GREET;
        }
        if (screen || s->stable || reaction != NO_REACTION) {
            s->activity_at = now;
            s->asleep = false;
        } else if (quiet >= (s->dark ? DARK_IDLE_MS : IDLE_MS)) {
            s->asleep = true;
        }
        if (screen || now - s->reaction_at >= EFFECT_MS) s->effect = NO_REACTION;
        if (reaction != NO_REACTION) {
            s->effect = reaction;
            s->reaction_at = now;
        }
    }
    lights(s, now, out);
    return reaction;
}
