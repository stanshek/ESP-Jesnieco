#!/bin/bash
# Offline fixtures. No installed Hermes, user profile, device or TTS model needed.
set -eu -o pipefail
umask 077
python_bin="${1:-${JESNIECO_PYTHON:-python3.12}}"
case "$python_bin" in
  /*) ;;
  */*) python_bin="$PWD/$python_bin" ;;
esac
cd "$(dirname "$0")/../bridge"
test_home="$(mktemp -d "${TMPDIR:-/tmp}/jesnieco-tests.XXXXXXXX")"
trap 'rm -rf -- "$test_home"' EXIT
unset PYTHONHOME PYTHONPATH PYTHONOPTIMIZE JESNIECO_TEST_HERMES_INDEX
export HOME="$test_home" PYTHONDONTWRITEBYTECODE=1
"$python_bin" -E -s -B -m unittest discover -q -p 'test_*.py'
