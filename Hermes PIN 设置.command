#!/bin/zsh -f
set -eu
umask 077
export LANG=zh_CN.UTF-8
cd "$HOME/Library/Application Support/Jesnieco Voice" || exit 1
env/bin/python -E -s -B - <<'PY'
from pin_access import PinAccess
from voice_server import STATE
auth = PinAccess(STATE)
if auth.status() == 200:
    print("PIN 已设置。直接在设备上输入即可。这里不会显示或覆盖 PIN。")
elif auth.arm():
    print("请在 10 分钟内，在手里的 Mosaico 上设定 6 位 PIN 并重复一次。")
    print("如果设备正在等待连接，请稍等几秒。不要在电脑或聊天窗口输入 PIN。")
else:
    print("无法开启设置。请检查 Bridge 服务和本机 PIN 文件的状态。")
    raise SystemExit(1)
PY
