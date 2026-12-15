#pragma once
#include <stddef.h>
#include <stdint.h>
#include "esp_err.h"

enum { JPEG_ENC_ALLOC_OUTPUT_BUFFER = 1, JPEG_ENCODE_IN_FORMAT_YUV422, JPEG_DOWN_SAMPLING_YUV422 };
typedef struct mock_encoder *jpeg_encoder_handle_t;
typedef struct { int timeout_ms; } jpeg_encode_engine_cfg_t;
typedef struct { int buffer_direction; } jpeg_encode_memory_alloc_cfg_t;
typedef struct {
    uint32_t width, height;
    int src_type, sub_sample, image_quality;
} jpeg_encode_cfg_t;

void *jpeg_alloc_encoder_mem(size_t size, const jpeg_encode_memory_alloc_cfg_t *cfg, size_t *capacity);
esp_err_t jpeg_new_encoder_engine(const jpeg_encode_engine_cfg_t *cfg, jpeg_encoder_handle_t *out);
esp_err_t jpeg_del_encoder_engine(jpeg_encoder_handle_t engine);
esp_err_t jpeg_encoder_process(jpeg_encoder_handle_t engine, const jpeg_encode_cfg_t *cfg,
                               const uint8_t *raw, uint32_t length, uint8_t *out,
                               uint32_t capacity, uint32_t *size);
