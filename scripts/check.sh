#!/bin/bash
set -eu -o pipefail
umask 077
export PYTHONDONTWRITEBYTECODE=1
cd "$(dirname "$0")/.."
bash scripts/test_bridge.sh
bash checks/adpcm/run.sh
bash checks/ui/run_motion.sh
bash checks/interaction/run.sh
bash checks/display/run.sh
bash checks/camera/run.sh
bash checks/vision_link/run.sh
bash checks/photo_flow/run.sh
w="$HOME/Library/Caches/ESP-Jesnieco-Build/esp-mosaico-vibe/projects/jesnieco"
# Host HTTP mocks do not allocate mbedTLS buffers. Check the actual SDK build.
for setting in SPIRAM_USE_MALLOC FREERTOS_TASK_CREATE_ALLOW_EXT_MEM MBEDTLS_DEFAULT_MEM_ALLOC MBEDTLS_CERTIFICATE_BUNDLE_DEFAULT_FULL MBEDTLS_HAVE_TIME_DATE; do
    grep -qx "#define CONFIG_${setting} 1" "$w/build/config/sdkconfig.h" || {
        echo "Missing build setting CONFIG_${setting}" >&2
        exit 1
    }
done
u=firmware/components/app_hello
b="$w/build/esp-idf/app_hello/gsp_gen_bundle"
g="$w/managed_components/espressif__esp-gsp"
out="$HOME/Library/Caches/ESP-Jesnieco-Build/ui-controls"
clang -std=c11 -Wall -O1 -g -fsanitize=address,undefined -fno-sanitize-recover=all -Wl,-dead_strip -I"$u" -I"$u/include" -I"$u/../app_usage/include" -I"$b" -I"$g/include" -DJESNIECO_PET_PACK_PATH="\"$PWD/$u/pet_data/pet.pack\"" checks/ui/controls.c "$u/usage_view.c" "$u/team_view.c" "$u/quota_view.c" "$u/team_state.c" "$u/../app_usage/app_usage.c" "$u/pet_motion.c" "$u/pet_frames.c" "$u/ambient.c" -o "$out"
"$out"
