#!/bin/bash
# Exercise the coordinator synchronously. No SDK, camera, microphone or network.
set -euo pipefail
umask 077
here="$(cd "$(dirname "$0")" && pwd -P)"
app="$here/../../firmware/components"
out="$(mktemp -d "${TMPDIR:-/tmp}/jesnieco-photo-flow.XXXXXXXX")"
trap 'rm -rf "$out"' EXIT
mkdir "$out/bsp" "$out/driver" "$out/freertos" "$out/mbedtls"
for header in bsp/esp_mosaico driver/gpio esp_heap_caps esp_iris esp_random esp_timer freertos/semphr mbedtls/platform_util nvs; do
    printf '#include "mock_sdk.h"\n' >"$out/$header.h"
done
clang -std=gnu11 -O1 -g -Wall -Wextra -Werror -fno-omit-frame-pointer \
    -fsanitize=address,undefined -fno-sanitize-recover=all -Wl,-dead_strip \
    -I"$out" -I"$here" -I"$here/../interaction/stubs" -I"$app/app_assistant" \
    -I"$app/app_assistant/include" -I"$app/app_camera/include" -I"$app/app_link/include" \
    -I"$app/app_hello/include" -I"$app/app_usage/include" -I"$app/app_voice/include" \
    "$here/test.c" -o "$out/test"
ASAN_OPTIONS=halt_on_error=1 UBSAN_OPTIONS=halt_on_error=1 "$out/test"
