#!/bin/zsh -f
export LANG=zh_CN.UTF-8
manager="${0:A:h}/bridge/manage.py"
if [[ -r "$manager" && -x /usr/bin/python3 ]]; then
    /usr/bin/python3 -I -B -X utf8 "$manager" 2>/dev/null && exit 0
fi
printf '%s\n' '管理工具未能正常运行。请确认保留了完整目录和系统 Python 3。'
read -r '?按回车退出。'
