#!/bin/bash
set -euo pipefail
umask 077
here="$(cd "$(dirname "$0")" && pwd -P)"
out="$(mktemp -d "${TMPDIR:-/tmp}/jesnieco-display.XXXXXXXX")"
trap 'rm -rf "$out"' EXIT
mkdir "$out/bsp"
for header in bsp/esp_mosaico esp_lcd_io_spi esp_log; do
    printf '#include "mock_sdk.h"\n' >"$out/$header.h"
done
clang -std=c11 -O1 -g -Wall -Wextra -Werror -fno-omit-frame-pointer \
    -fsanitize=address,undefined -fno-sanitize-recover=all -I"$out" -I"$here" \
    "$here/test.c" "$here/../../firmware/components/app_display/panel_io.c" -o "$out/test"
"$out/test"
