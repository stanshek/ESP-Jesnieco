// SPDX-License-Identifier: Apache-2.0
#include "ima_voice.h"

/* Headerless IMA ADPCM, matching Python audioop with initial state None.
 * Packet boundaries are independent. No state is shared between calls. */
static const int16_t steps[] = {
        7,     8,     9,    10,    11,    12,    13,    14,    16,    17,
       19,    21,    23,    25,    28,    31,    34,    37,    41,    45,
       50,    55,    60,    66,    73,    80,    88,    97,   107,   118,
      130,   143,   157,   173,   190,   209,   230,   253,   279,   307,
      337,   371,   408,   449,   494,   544,   598,   658,   724,   796,
      876,   963,  1060,  1166,  1282,  1411,  1552,  1707,  1878,  2066,
     2272,  2499,  2749,  3024,  3327,  3660,  4026,  4428,  4871,  5358,
     5894,  6484,  7132,  7845,  8630,  9493, 10442, 11487, 12635, 13899,
    15289, 16818, 18500, 20350, 22385, 24623, 27086, 29794, 32767
};

static const int8_t index_delta[] = {-1, -1, -1, -1, 2, 4, 6, 8};
enum { LAST_INDEX = sizeof(steps) / sizeof(steps[0]) - 1, SIGN_BIT = 8 };

typedef struct {
    int32_t predictor;
    int index;
} ima_state_t;

static inline int16_t reconstruct(ima_state_t *state, unsigned code)
{
    const int32_t step = steps[state->index];
    /* Truncate each contribution separately, including on the encoder. */
    int32_t delta = step >> 3;
    if (code & 4u) {
        delta += step;
    }
    if (code & 2u) {
        delta += step >> 1;
    }
    if (code & 1u) {
        delta += step >> 2;
    }
    state->predictor += (code & SIGN_BIT) ? -delta : delta;
    if (state->predictor < INT16_MIN) {
        state->predictor = INT16_MIN;
    } else if (state->predictor > INT16_MAX) {
        state->predictor = INT16_MAX;
    }
    state->index += index_delta[code & 7u];
    if (state->index < 0) {
        state->index = 0;
    } else if (state->index > LAST_INDEX) {
        state->index = LAST_INDEX;
    }
    return (int16_t)state->predictor;
}

static inline unsigned quantize(ima_state_t *state, int16_t sample)
{
    int32_t difference = (int32_t)sample - state->predictor;
    unsigned code = 0;
    if (difference < 0) {
        difference = -difference;
        code = SIGN_BIT;
    }
    int32_t threshold = steps[state->index];
    for (unsigned bit = 4; bit; bit >>= 1) {
        if (difference >= threshold) {
            difference -= threshold;
            code |= bit;
        }
        threshold >>= 1;
    }
    reconstruct(state, code);
    return code;
}

size_t ima_voice_encode(const int16_t *pcm, size_t samples, uint8_t *output)
{
    ima_state_t state = {0};
    size_t written = 0;
    while (samples) {
        const unsigned hi = quantize(&state, *pcm++);
        --samples;
        const unsigned lo = quantize(&state, samples ? *pcm++ : 0);
        if (samples) {
            --samples;
        }
        output[written++] = (uint8_t)((hi << 4) | lo);
    }
    return written;
}

void ima_voice_decode(const uint8_t *input, size_t bytes, int16_t *pcm)
{
    ima_state_t state = {0};
    for (size_t i = 0; i < bytes; ++i) {
        *pcm++ = reconstruct(&state, input[i] >> 4);
        *pcm++ = reconstruct(&state, input[i] & 15u);
    }
}
