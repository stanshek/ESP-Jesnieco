#pragma once
void vTaskDelay(int ticks);
void vTaskDelete(void *task);
int xTaskCreate(void (*entry)(void *), const char *name, int bytes, void *arg, int priority, void *handle);
