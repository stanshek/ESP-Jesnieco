#!/bin/bash
# Build only. This script never connects to hardware or deploys a service.
set -eo pipefail
umask 077
here="$(cd "$(dirname "$0")" && pwd -P)"
export PATH="/opt/homebrew/opt/python@3.12/libexec/bin:$PATH"
export PYTHONDONTWRITEBYTECODE=1
# The camera BSP applies a DVP patch to IDF_PATH during configuration.
private_idf="$(python3.12 "$here/prepare_idf.py" --for-build)"
ws="$(python3.12 "$here/prepare.py")"
cd "$ws"
export IDF_TOOLS_PATH="${private_idf}-tools"
# Use the real interpreter path, matching the shebangs in the installed venv.
export IDF_PYTHON_ENV_PATH="$(cd "$IDF_TOOLS_PATH/python_env/idf6.2_py3.12_env" && pwd -P)"
. "$private_idf/export.sh" >../export.log 2>&1 || { tail -8 ../export.log; exit 1; }
[ "$IDF_PATH" = "$private_idf" ] || { echo "独立 ESP-IDF 环境未生效"; exit 1; }
export ESP_IRIS_PYTHON="${ESP_IRIS_PYTHON:-$(find "$HOME/Library/Application Support/esp-mosaico/runtimes/esp-iris" -path '*/py3.12/bin/python' |head -1)}"
[ -x "$ESP_IRIS_PYTHON" ] || { echo '未找到本机 ESP-Iris Python 3.12 运行时'; exit 1; }
runner="submodule/esp-mosaico-utils/mosaico-tools/skills/idf-low-noise-build/scripts/idf_low_noise_build.py"
app="projects/jesnieco"
python "$runner" --project "$app" --idf-path "$private_idf" doctor >../doctor.log 2>&1 || { tail -15 ../doctor.log; exit 1; }
echo "ESP-IDF doctor OK"
python "$private_idf/tools/idf.py" -C "$app" -D IDF_TARGET=esp32s31 -D ESP_IRIS_PYTHON="$ESP_IRIS_PYTHON" reconfigure >../reconfigure.log 2>&1 || { tail -23 ../reconfigure.log; exit 1; }
python "$here/prepare_idf.py" --verify
python "$runner" --project "$app" --idf-path "$private_idf" build
cmake --build "$app/build" --target system-update-bundle >../bundle.log 2>&1 || { tail -10 ../bundle.log; exit 1; }
echo "$ws/$app/build/Jesnieco-system-update.irisfw"
