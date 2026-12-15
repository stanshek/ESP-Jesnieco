#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
src="../../firmware/components/app_hello"
out=$(mktemp -d)
trap 'rm -rf "$out"' EXIT
flags=(-std=c11 -Wall -Wextra -Wconversion -Werror -pedantic -I"$src" motion_test.c "$src/pet_motion.c")
clang "${flags[@]}" -O2 -o "$out/motion"
"$out/motion"
clang "${flags[@]}" -O1 -g -fno-omit-frame-pointer -fsanitize=address,undefined -fno-sanitize-recover=all -o "$out/sanitized"
ASAN_OPTIONS=halt_on_error=1 UBSAN_OPTIONS=halt_on_error=1 "$out/sanitized"
