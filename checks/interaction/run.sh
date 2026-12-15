#!/bin/bash
# Exercise the real adapter against the BSP headers without IDF or a device.
set -euo pipefail
umask 077
here="$(cd "$(dirname "$0")" && pwd -P)"
app="$here/../../firmware/components"
bsp="$here/../../../esp-mosaico-vibe/submodule/esp-mosaico-bsp/components"
out="$(mktemp -d "${TMPDIR:-/tmp}/jesnieco-interaction.XXXXXXXX")"
trap 'rm -rf "$out"' EXIT
clang -std=c11 -O1 -g -Wall -Wextra -Wconversion -Werror \
    -fno-omit-frame-pointer -fsanitize=address,undefined -fno-sanitize-recover=all \
    -I"$here/stubs" -I"$app/app_interaction/include" \
    -I"$app/app_hello/include" -I"$app/app_usage/include" \
    -I"$bsp/mosaico_module_interact/include" -I"$bsp/mosaico_module_mgr/include" \
    "$here/interaction_test.c" "$app/app_interaction/app_interaction.c" -o "$out/test"
ASAN_OPTIONS=halt_on_error=1 UBSAN_OPTIONS=halt_on_error=1 "$out/test"
