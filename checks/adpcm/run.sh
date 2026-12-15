#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
SRC="../../firmware/components/app_link"
out="$HOME/Library/Caches/ESP-Jesnieco-Build/adpcm"
mkdir -p "$out"
flags=(-std=c11 -Wall -Wextra -Wconversion -Werror -pedantic -I"$SRC" check.c "$SRC/ima_voice.c")
clang "${flags[@]}" -O2 -o "$out/reference-test"
clang "${flags[@]}" -O1 -g -fno-omit-frame-pointer -fsanitize=address,undefined -fno-sanitize-recover=all -o "$out/sanitizer-test"
python3.12 vectors.py | "$out/reference-test"
python3.12 vectors.py | ASAN_OPTIONS=halt_on_error=1 UBSAN_OPTIONS=halt_on_error=1 "$out/sanitizer-test"
