"""Manage just the ESP-Mosaico HTTPS route on this Mac. Requires Python 3.9+."""
from copy import deepcopy
import http.client
import json
import re
import socket
import subprocess
import sys


SOCKET = "/var/run/tailscaled.socket"
API = "/localapi/v0/"
SERVICE = "local.jesnieco.hermes-voice"
TARGET = "http://127.0.0.1:18734"
STATE_TEXT = {
    "on": "已开启（公网入口）",
    "off": "已关闭",
    "conflict": "发现其他配置或未知格式，已锁定操作",
}


class LocalConnection(http.client.HTTPConnection):
    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(5)
        self.sock.connect(SOCKET)


def request(path, body=None, etag=None):
    """Use the local daemon's conditional update. Never print responses or errors."""
    conn = LocalConnection("local-tailscaled.sock")
    try:
        if body is None:
            conn.request("GET", API + path)
        else:
            if path != "serve-config" or not etag:
                raise ValueError()
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            conn.request("POST", API + path, data,
                         {"Content-Type": "application/json", "If-Match": etag})
        response = conn.getresponse()
        raw = response.read()
        if response.status != 200:
            raise RuntimeError()
        return (json.loads(raw) if body is None else None), response.getheader("ETag")
    finally:
        conn.close()


def snapshot():
    status, _ = request("status?peers=false")
    name = status["Self"]["DNSName"].rstrip(".")
    if not name or ":" in name:
        raise ValueError()
    config, etag = request("serve-config")
    if not isinstance(config, dict) or not etag:
        raise ValueError()
    return name + ":443", config, etag, status.get("BackendState") == "Running"


def route(host):
    return {
        "TCP": {"443": {"HTTPS": True}},
        "Web": {host: {"Handlers": {"/": {"Proxy": TARGET}}}},
        "AllowFunnel": {host: True},
    }


def state(host, config):
    # Reject unfamiliar schemas, foreground sessions and nested service listeners.
    expected = route(host)
    if config.keys() - expected.keys():
        return "conflict"
    found = {}
    for section in expected:
        entries = config.get(section, {})
        if not isinstance(entries, dict):
            return "conflict"
        items = {}
        for key, value in entries.items():
            port = key if section == "TCP" else key.rpartition(":")[2]
            if not port.isdecimal() or str(int(port)) != port:
                return "conflict"
            if port == "443":
                items[key] = value
        found[section] = items
    if not any(found.values()):
        return "off"
    # Strict JSON comparison also distinguishes true from integer 1.
    if json.dumps(found, sort_keys=True) == json.dumps(expected, sort_keys=True):
        return "on"
    return "conflict"


def bridge_running():
    """Only reopen when the dedicated launch agent owns the sole loopback listener."""
    def read(args):
        return subprocess.run(args, capture_output=True, text=True, timeout=4,
                              stdin=subprocess.DEVNULL, check=True).stdout
    try:
        job = read(["/bin/launchctl", "list", SERVICE])
        pid = re.search(r'"PID"\s*=\s*(\d+);', job)
        sockets = read(["/usr/sbin/lsof", "-nP", "-iTCP:18734", "-sTCP:LISTEN", "-Fpn"])
        listeners = [v for v in sockets.splitlines() if v.startswith(("p", "n"))]
        return bool(pid and listeners == ["p" + pid[1], "n127.0.0.1:18734"])
    except (OSError, subprocess.SubprocessError):
        return False


def change(before, desired):
    host, config, etag, online = before
    current = state(host, config)
    if (current, desired) not in (("on", "off"), ("off", "on")):
        return "当前状态不允许这项操作，未做更改。"
    if desired == "on" and (not online or not bridge_running()):
        return "请先确认 Tailscale 在线且本机语音服务正常，未开启公网入口。"
    updated = deepcopy(config)
    for section, entry in route(host).items():
        if desired == "on":
            updated.setdefault(section, {}).update(entry)
        else:
            del updated[section][next(iter(entry))]
            if not updated[section]:
                del updated[section]
    if snapshot() != before:
        return "状态有变，请刷新后重新选择。未做更改。"
    # If any process modifies Serve between GET and POST, the daemon rejects it.
    request("serve-config", updated, etag)
    new_host, actual, _, _ = snapshot()
    if new_host != host or actual != updated or state(host, actual) != desired:
        return "配置回读与预期不同，已停止。请核对状态，勿重复操作。"
    return "入口" + STATE_TEXT[desired] + "。已核对其他端口配置保持不变。"


def main():
    print("ESP-Mosaico  ·  Hermes 语音连接管理")
    print("只管理这台 Mac 的 Tailscale Funnel 443。关闭入口不会停止本机服务。")
    while True:
        before = None
        try:
            before = snapshot()
            host, config, _, online = before
            current = state(host, config)
            print("\n公网入口配置　" + STATE_TEXT[current])
            print("Tailscale 　  " + ("在线" if online else "未连接"))
            print("本机语音服务　" + ("正在监听" if bridge_running() else "未确认正在监听"))
            print("这里仅检查本机配置。设备是否能对话，需在设备上试一次。")
        except Exception:
            before = None
            print("\n无法核实本机状态，已锁定操作。请检查 Tailscale。")
        if sys.argv[1:] == ["--status"]:
            return 0 if before and current != "conflict" else 1
        choice = input("\n1 刷新　 2 关闭公网入口　 3 重新开启　 0 退出\n请选择（直接回车退出） › ").strip()
        if choice in ("", "0"):
            return 0
        if not before or choice == "1":
            continue
        if choice not in ("2", "3"):
            print("请输入菜单中的数字。")
            continue
        desired = "on" if choice == "3" else "off"
        if current == "conflict" or current == desired:
            print("不需要更改或存在冲突，未操作。")
            continue
        warning = ("重新开启后，公网可访问语音入口，重启后仍有效。" if desired == "on"
                   else "关闭后，设备将无法通过这个公网入口联系 Hermes。")
        if input(warning + "\n确认请输入 Y，其他输入取消 › ").strip().upper() != "Y":
            print("已取消。")
            continue
        try:
            print(change(before, desired))
        except Exception:
            print("未能确认结果。请先核对刷新后的状态，勿重复操作。")


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (KeyboardInterrupt, EOFError):
        print("\n已退出。若中断了操作，请重新查看状态。")
    except Exception:
        print("无法完成操作。请重新启动管理工具，核对状态。")
        sys.exit(1)
