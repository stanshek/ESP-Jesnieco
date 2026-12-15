#!/bin/bash
# Real capture adapter and official BSP types with synthetic DMA and camera calls.
set -euo pipefail
umask 077
here="$(cd "$(dirname "$0")" && pwd -P)"
app="$here/../../firmware/components/app_camera"
bsp="$here/../../../esp-mosaico-vibe/submodule/esp-mosaico-bsp/components"
out="$(mktemp -d "${TMPDIR:-/tmp}/jesnieco-camera.XXXXXXXX")"
trap 'rm -rf "$out"' EXIT
clang -std=c11 -O1 -g -Wall -Wextra -Wconversion -Werror \
    -fsanitize=address,undefined -fno-sanitize-recover=all -fno-omit-frame-pointer \
    -I"$here/stubs" -I"$here/../interaction/stubs" -I"$app/include" \
    -I"$bsp/mosaico_module_camera/include" -I"$bsp/mosaico_module_mgr/include" \
    "$here/camera_test.c" "$app/app_camera.c" -o "$out/test"
ASAN_OPTIONS=halt_on_error=1 UBSAN_OPTIONS=halt_on_error=1 "$out/test"
