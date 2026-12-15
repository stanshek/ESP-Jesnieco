#pragma once
void mock_warning(const char *tag, const char *message, const char *reason);
#define ESP_LOGW(tag, message, reason) mock_warning(tag, message, reason)
