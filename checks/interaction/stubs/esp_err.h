#pragma once
typedef int esp_err_t;
enum { ESP_OK, ESP_ERR_INVALID_ARG, ESP_ERR_NO_MEM, ESP_ERR_TIMEOUT, ESP_ERR_NOT_FOUND, ESP_FAIL };
enum { ESP_ERR_INVALID_STATE = 10, ESP_ERR_INVALID_SIZE, ESP_ERR_INVALID_RESPONSE };
static inline const char *esp_err_to_name(esp_err_t err)
{
    (void)err;
    return "mock";
}
