// SPDX-License-Identifier: Apache-2.0
#pragma once

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/** Encode one 16 kHz mono PCM16 block, starting with predictor and index zero.
 * Reserve ceil(samples / 2) non-overlapping bytes. Odd blocks append a zero
 * PCM sample. Returns the number of bytes written, first sample in high nibble. */
size_t ima_voice_encode(const int16_t *pcm, size_t samples, uint8_t *output);

/** Decode a fresh headerless IMA block to 2 * bytes non-overlapping PCM16
 * samples. Discard the last sample if the original frame length was odd. */
void ima_voice_decode(const uint8_t *input, size_t bytes, int16_t *pcm);

#ifdef __cplusplus
}
#endif
