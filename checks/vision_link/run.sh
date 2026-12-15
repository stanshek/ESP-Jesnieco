#!/bin/bash
# Run the transport with a fake station, HTTP client and PIN session. No device or network.
set -euo pipefail
umask 077
here="$(cd "$(dirname "$0")" && pwd -P)"
app="$here/../../firmware/components"
out="$(mktemp -d "${TMPDIR:-/tmp}/jesnieco-vision-link.XXXXXXXX")"
trap 'rm -rf "$out"' EXIT
mkdir "$out/freertos" "$out/mbedtls"
for header in esp_err esp_heap_caps esp_wifi freertos/FreeRTOS freertos/task \
              freertos/idf_additions freertos/queue esp_crt_bundle \
              esp_http_client esp_log esp_timer mbedtls/platform_util nvs sdkconfig; do
    printf '#include "mock_sdk.h"\n' >"$out/$header.h"
done
clang -std=c11 -O1 -g -Wall -Wextra -Werror -fno-omit-frame-pointer \
    -fsanitize=address,undefined -fno-sanitize-recover=all \
    -I"$out" -I"$here" -I"$app/app_link/include" -I"$app/app_usage/include" \
    "$here/test.c" "$app/app_link/app_link.c" "$app/app_link/ima_voice.c" \
    "$app/app_usage/app_usage.c" -o "$out/test"
# Generate test vectors from the production encoder. No collectors or credentials.
python3.12 -IB - "$here/../../bridge" <<'PY' >"$out/center.bin"
from datetime import datetime
import sys
sys.path.insert(0, sys.argv[1])
from work_center import SHANGHAI, Source, Task, encode
from quota_sources import Quota

stamp = datetime(2026, 12, 1, 12, 34, tzinfo=SHANGHAI)
now = int(stamp.timestamp())
sources = [Source()] * 8
sources[0] = Source(True, (Task(1, 0, 1, 5, now, '测试'), Task(2, 0, 5, 5, now-120, 'A')))
sources[1] = Source(True, (Task(3, 1, 6, 1, now, 'B'),))
sources[3] = Source(True, (), (2, 1, 0))
quotas = [Quota('Codex', '5h', 18, 25, now+61),
          Quota('Gemini', 'Pro', None, None, None),
          Quota('DeepSeek', '', None, None, None, amount='¥1.23')]
for seen in (set(), {3}):
    frame, _ = encode(sources, {'Grok Bot'}, quotas, seen, stamp)
    sys.stdout.buffer.write(frame)
PY
ASAN_OPTIONS=halt_on_error=1 UBSAN_OPTIONS=halt_on_error=1 "$out/test" <"$out/center.bin"
