# Jesnieco 安装与验收 / Setup and verification

适用于 Apple Silicon Mac 和已有可用 Vibe Mode 的 ESP-Mosaico。此流程按仓库源码整理，尚未在全新 Mac 上端到端复现。官方 SDK、Hermes、模型、录音、Tailscale 和设备凭据均需自行准备。只做开发可完成第 1–2 节后停止。

For an Apple Silicon Mac and an ESP-Mosaico with working Vibe Mode. This source-based guide has not been reproduced end to end on a clean Mac. Supply the vendor SDK, Hermes, models, reference audio, Tailscale and credentials separately. For build and host tests only, stop after sections 1–2.

> **先确认风险 / Before proceeding**
>
> 第 5 节安装登录后自动运行的用户服务。第 6 节可将整个桥接服务公开至互联网。第 7 节写入实体设备。三项操作相互独立，每一步失败都先停下。请保留可用的官方恢复方式和备份。
>
> Section 5 installs a persistent login agent. Section 6 can expose the whole bridge to the Internet. Section 7 writes to hardware. Treat each as a separate decision. Stop on any failure and keep a verified vendor recovery path and backups.

## 1. 环境与目录 / Host and directories

在项目根目录用同一个普通用户的 Bash 终端逐段运行。替换示例路径。不要使用 `sudo`、`python -O`、`PYTHONOPTIMIZE` 或 shell 跟踪。检查脚本使用断言。私有目录应由当前用户拥有，目录权限 `0700`、敏感文件 `0600`，不要使用符号链接、共享目录或云同步。已有安装请先阅读第 9 节。

Run the blocks individually from the repository root in the same Bash session as your logged-in user. Replace placeholder paths. Avoid `sudo`, optimized Python, `PYTHONOPTIMIZE` and shell tracing. Checks depend on assertions. Use user-owned private directories (mode `0700`) and secret files (`0600`) outside synced folders, without symlinks. Read section 9 before changing an existing installation.

```bash
umask 077
unset PYTHONOPTIMIZE
STATE="$HOME/Library/Application Support/Jesnieco Voice"
CHECKS="$STATE/checks"
WS="$HOME/Library/Caches/ESP-Jesnieco-Build/esp-mosaico-vibe"
APP="$WS/projects/jesnieco"
BUNDLE="$APP/build/Jesnieco-system-update.irisfw"
PY="$STATE/env/bin/python"
mkdir -p "$CHECKS"
python3.12 -m venv "$STATE/env"
"$PY" -m pip install -r bridge/requirements.txt
"$PY" -m pip check
```

桥接使用 Python 3.12 的 `audioop`。Hermes、ESP-Iris、ESP-IDF 和语音合成各用独立环境。[桥接依赖](../bridge/requirements.txt) 不包含这些运行时。安装依赖和首次构建可能访问网络。

The bridge uses Python 3.12's `audioop`. Hermes, ESP-Iris, ESP-IDF and speech synthesis each have a separate environment. [Bridge requirements](../bridge/requirements.txt) exclude these runtimes. Package installation and the first build may use the network.

## 2. SDK 与构建 / SDK and build

| 准备项 / Requirement | 必须满足 / Required setup |
| --- | --- |
| macOS | Xcode Command Line Tools, Clang, Swift 6, Git, CMake, Ninja, rsync, Homebrew Python 3.12. 本地 APFS 需支持 `/bin/cp -cR`，构建缓存路径无空格或符号链接。 Use an APFS volume supporting clone copies and a cache path without spaces or symlinks. |
| ESP-Mosaico | 按厂商流程取得兼容框架和全部子模块，与本项目并列放置为 `../esp-mosaico-vibe`。 Install the compatible official framework and all submodules in that sibling directory, including `mosaico.py`, BSP camera patches, Mosaico tools, GSP tooling and ESP-Iris. |
| ESP-IDF | 独立、干净的完整 Git 检出，含子模块和真实 `.git` 目录。 Use a clean standalone checkout with submodules and a real `.git` directory at `7b9cc1ac79f865983f59bb8ff3ff43eb74ff1dbe`. |
| ESP32-S31 | 在上述 IDF 版本下按官方说明安装 `esp32s31` 工具链和 Python 3.12 环境。 Install the target tools with the pinned SDK's installer. The scripts expect the IDF 6.2 directory layout below. |

本次构建使用 [esp-mosaico-vibe](https://github.com/esp-mosaico/esp-mosaico-vibe) 提交 `1fbf0f704e8a30d2acdc7d4416d5895cfc96dd45`，包含对应的 BSP 和工具子模块。框架由使用者另行获取。

The reference build used the framework revision above, with its matching BSP and tools submodules. Obtain those dependencies separately.

使用厂商安装的实际 ESP-Iris Python 路径。下列检查应全部成功。仓库没有锁定外部框架的全部版本，不能保证任意最新版兼容。

Set the actual path to the vendor's ESP-Iris Python. All checks below must pass. The repository does not pin the entire external framework. Compatibility with arbitrary newer releases is unverified.

```bash
export IDF_PATH="$HOME/esp/esp-idf-7b9cc1ac"
export IDF_TOOLS_PATH="$HOME/.espressif"
export ESP_IRIS_PYTHON="/path/to/esp-iris/py3.12/bin/python"
test -f ../esp-mosaico-vibe/mosaico.py
test -d "$IDF_PATH/.git"
test "$(git -C "$IDF_PATH" rev-parse HEAD)" = 7b9cc1ac79f865983f59bb8ff3ff43eb74ff1dbe
test -d "$IDF_TOOLS_PATH/tools"
test -x "$IDF_TOOLS_PATH/python_env/idf6.2_py3.12_env/bin/python"
test -f "$IDF_TOOLS_PATH/espidf.constraints.v6.2.txt"
test -x "$ESP_IRIS_PYTHON"
```

```bash
bash scripts/build.sh &&
  test -s "$BUNDLE" &&
  JESNIECO_PYTHON="$PY" bash scripts/check.sh &&
  shasum -a 256 "$BUNDLE"
```

[构建脚本](../scripts/build.sh) 在缓存中组装工作区，隔离 IDF 和摄像头补丁，生成完整系统包。[检查脚本](../scripts/check.sh) 依赖生成的配置与 UI 资源。记录本次包的 SHA-256，写入前复核。自行计算的摘要只能发现后续变化。以上步骤不会刷机、安装服务或验证真机。

The [build script](../scripts/build.sh) stages a cached workspace, isolates camera patches and produces a full system bundle. [Host checks](../scripts/check.sh) require its generated configuration and UI assets. Record the SHA-256 and compare it before updating. A locally computed hash only detects subsequent changes. These steps neither install services nor write to or validate a device.

**构建警告 / Build warnings**

本次构建中，ESP-IDF 跳过了未信任的 ESP-Iris 组件扩展。构建仍然完成，无需为消除警告放宽信任设置。应用镜像能装入 `main_app`，但大于 `vibe_mode` 的容量。后者用于恢复，不可把 Jesnieco 写到该分区。请使用完整系统包和官方更新流程。

In the reference build, ESP-IDF skipped an untrusted ESP-Iris component extension. The build completed without relaxing trust settings. The application fits `main_app` and exceeds the smaller `vibe_mode` recovery partition. Never write the application to the recovery partition. Use the full bundle and vendor update workflow.

## 3. Hermes 与推理服务 / Hermes and inference

### Hermes

按 Hermes 的安装说明，在同一 Mac 用户下配置模型、登录与最小必要工具权限，启动本地 Gateway。先在 Hermes 中完成一次无副作用的问答。确认其审批策略和模型提供方。语音转写后的问题会交给 Hermes，可能转发给外部提供方，工具调用可能更改文件或服务。

Follow the Hermes installation instructions under the same macOS user. Configure a model, sign in, limit tool permissions, start the local gateway and test a harmless question in Hermes. Review approval settings and the model provider. Hermes may send transcripts to an external provider and tools can change files or services.

[桥接客户端](../bridge/native_gateway.py) 使用以下固定路径和本机控制端点。检查只确认能发现端点，尚未验证会话、提交、事件和原生审批接口的兼容性。请勿用远程 URL 替代本机 Gateway。

The [native client](../bridge/native_gateway.py) expects the paths and local control endpoint below. Discovery alone does not test session creation, prompt submission, event streaming or native approval compatibility. A remote URL cannot substitute for this local gateway.

```bash
"$HOME/.hermes/hermes-agent/venv/bin/python" -I -B - <<'PY'
import os, sys
from pathlib import Path
home = Path.home() / ".hermes"
os.environ["HERMES_HOME"] = str(home)
sys.path.insert(0, str(home / "hermes-agent"))
from hermes_cli.gateway_client import connect_gateway
from hermes_cli.gateway_runtime import discover_gateway_endpoint
found = discover_gateway_endpoint(home)
assert found.state == "ready" and found.endpoint is not None
print("Local gateway discovered")
PY
```

### 本机语音识别与看图 / Local transcription and vision

另行准备监听 `127.0.0.1:8000` 的兼容服务，分别用无隐私的中文录音和图片验证以下两项。将该服务的 Bearer 密钥单独存为 `~/.omlx/agent-api-key`，仅存密钥值。不要把密钥粘进仓库、命令行或聊天。确认服务按预期本地处理数据。

Run a compatible service on `127.0.0.1:8000`. Test both endpoints independently with non-sensitive Mandarin audio and an image. Save just its bearer secret in `~/.omlx/agent-api-key` using a private editor. Keep it out of the repository, shell commands and chat. Check that your service processes inputs locally as intended.

| 设置 / Setting | 接口 / Endpoint | 默认模型名 / Default model ID |
| --- | --- | --- |
| `asr` | `POST /v1/audio/transcriptions` · multipart WAV | `local-asr` |
| `vision` | `POST /v1/chat/completions` · JPEG data URL | `local-vision` |

如实际模型名称不同，在 `$STATE/models.json` 中配置本机服务识别的名称，示例值需替换。更改后需要重启桥接。此处不配置 Hermes 模型、服务地址或密钥。

If your model IDs differ, create `$STATE/models.json` with the actual IDs and restart the bridge after changes. Replace both examples. This file selects models only. Hermes configuration, endpoint addresses and credentials are separate.

```json
{
  "asr": "your-local-asr-model-id",
  "vision": "your-local-vision-model-id"
}
```

## 4. 离线女声或其他授权声音 / Offline voice

当前安装器要求完整的 TTS 环境。选用有权用于合成的清晰普通话参考音。项目不附带声音、权重或台词。参见[语音配置](../voice-samples/README.md)与[准备脚本](../scripts/prepare_voice.py)。

The installer requires a complete TTS environment. Use a clear Mandarin voice you have permission to synthesize. Audio, weights and transcripts are not included. See the [voice notes](../voice-samples/README.md) and [provisioning script](../scripts/prepare_voice.py).

- 使用可独立复制的 Python 3.11 发行版及干净虚拟环境。普通框架版 Python 可能无法迁移。 Use a relocatable Python 3.11 distribution and a clean virtual environment. Framework builds may fail relocation checks.
- 准备完整的 Qwen3-TTS-12Hz-1.7B-Base MLX 4-bit 目录。两个权重必须匹配脚本的 `PINNED`。 Use a complete local model with both tokenizers, regular files and both pinned weight hashes. Avoid symlinked download caches.
- 提供单声道、24 kHz、16 位 PCM WAV（最多 8 MiB）及逐字对应的 UTF-8 文本（最多 4096 字节）。 Supply a mono 24 kHz 16-bit PCM WAV up to 8 MiB and its exact UTF-8 transcript up to 4096 bytes.

```bash
TTS_ENV="/path/to/venv311"
"$TTS_ENV/bin/python" -m pip install 'mlx-audio==0.6.8' scipy
python3.12 -I -B scripts/prepare_voice.py \
  --env "$TTS_ENV" \
  --model "/path/to/qwen3-tts-base-4bit" \
  --wav "/path/to/authorized.wav" \
  --text "/path/to/transcript.txt"
```

初次导入会复制解释器、依赖、模型与参考材料到 `$STATE/jesnieco-tts`，离线试合成并写入清单。后续无参数复核。校验未通过时核查文件来源和环境，切勿跳过哈希校验。

First provisioning copies the interpreter, dependencies, model and reference materials into `$STATE/jesnieco-tts`, runs an offline synthesis test and records a manifest. Recheck later without arguments. Investigate any mismatch before proceeding.

```bash
python3.12 -I -B scripts/prepare_voice.py
```

## 5. 本机桥接 / Local bridge

模型文件和密钥文件要求当前用户拥有，单链接普通文件，权限 `0600` 或 `0400`，最多 4096 字节。`models.json` 如存在必须恰含两个字段。先验证能读取密钥，再用 `provision()` 生成独立的设备密钥。命令不会显示密钥，已有 `device.key` 会被校验并保留。

The model settings and bearer file must be regular single-link files owned by the user, mode `0600` or `0400`, at most 4096 bytes. If present, `models.json` must contain exactly the two fields above. Verify access to the model credential, then provision a separate device key. This prints neither secret and validates an existing `device.key` without replacing it.

```bash
(
  cd bridge || exit 1
  "$PY" -E -s -B -c 'from model_config import LOCAL_TOKEN; LOCAL_TOKEN.read_text(); from voice_server import provision; provision()'
)
```

首次安装前，确认 `127.0.0.1:18734` 空闲，当前用户已登录 macOS 图形界面。[安装器](../bridge/install_local.py) 会编译 Swift 识字工具，复制服务代码并注册 `~/Library/LaunchAgents/local.jesnieco.hermes-voice.plist`，登录时启动并保持运行。不要同时手动启动第二个服务。

Before first install, ensure port `127.0.0.1:18734` is free and the owner is logged into the macOS GUI. The [installer](../bridge/install_local.py) compiles a Swift text reader, stages the service and registers `~/Library/LaunchAgents/local.jesnieco.hermes-voice.plist` with RunAtLoad and KeepAlive. Avoid starting a second instance.

```bash
mkdir -p "$HOME/Library/LaunchAgents"
"$PY" -E -s -B bridge/install_local.py
```

等待服务启动后执行本地测试。首次未开放 PIN 设置时，成功输出中的 `PIN state 403` 属于预期。`201` 表示可登记，`200` 表示已有 PIN。这些是测试显示的内部状态。此检查不验证真实语音、网关或设备连接。

Once started, run the loopback test. On first install, `PIN state 403` is expected when enrollment is closed. The test reports internal states `201` for enrollment open and `200` for a configured PIN. This tests authentication boundaries, without exercising actual speech, Hermes turns or hardware.

```bash
"$PY" -E -s -B bridge/smoke.py
```

## 6. Tailscale 与互联网入口 / Tailscale and public access

**此步骤会改变公网可达性。** 固件只接受配对的 `.ts.net` 主机名和有效 HTTPS 证书。设备所在网络需要 DNS、校时和 HTTPS。普通 Wi-Fi 上的设备可能无法访问仅限 tailnet 的服务。此仓库的管理工具通过 Funnel 将公网 443 端口的 `/` 代理到 `http://127.0.0.1:18734`，重启后仍可能开放。设备密钥和 PIN 不能消除公网风险。没有公网发布许可时停在本机测试，或另行设计和验证私有网络。

**This step changes Internet exposure.** Firmware accepts a paired `.ts.net` host and valid HTTPS certificate. Device Wi-Fi must support DNS, time synchronization and outbound HTTPS. A tailnet-only route may be unreachable from ordinary Wi-Fi. The supplied manager publishes the entire bridge at `/` over public port 443 via Funnel, forwarding to `http://127.0.0.1:18734`. This can persist after reboot. The device key and PIN do not remove the risks of public access. Without permission to publish, stop at loopback testing or design and verify a private route separately.

1. 使用有权管理该节点的账号，确认 Tailscale 在线、HTTPS 与 Funnel 已获许可。管理器要求本机 API 支持 ETag，CLI 在 `PATH` 中且配对助手固定使用 `/opt/homebrew/bin/tailscale`。两者必须对应同一个节点。

   Sign in with permission to manage this node. Check HTTPS and Funnel eligibility. The manager requires a local API with ETag support. The CLI on `PATH` and `/opt/homebrew/bin/tailscale` used for pairing must refer to the same node.
2. 先检查状态。确认桥接正在监听，当前入口关闭且没有配置冲突。已有其他 Funnel、未知配置或工具不可用时停止，不清空现有路由。

   Check the status first. Confirm a live bridge listener, the route off and no conflict. Stop for other active Funnels, unexpected configuration or unsupported tooling. Keep existing routes intact.

```bash
test -S /var/run/tailscaled.socket
test -x /opt/homebrew/bin/tailscale
command -v tailscale
"$PY" -E -s -B bridge/manage.py --status
```

3. 仅首次启用前记录现有 Web 路由的摘要到私有 `$CHECKS/before-ts.json`。若文件已存在或命令失败，核查来源后再决定是否继续。请勿覆盖基线。

   Before initial activation, capture existing Web route hashes in private `$CHECKS/before-ts.json`. Investigate an existing file or failure. Preserve the original baseline.

```bash
"$PY" -E -s -B bridge/smoke.py --capture
```

4. 已确认愿意公开时，运行管理器，选择 `3`，阅读提示后输入 `Y`，查看状态并用 `0` 退出。验证 Web 路由摘要、允许的 Funnel 和 HTTPS 鉴权。若有异常，用同一管理器选择 `2` 和 `Y` 关闭并复查。关闭入口保留本机服务。

   Only if publishing is intended, run the manager, select `3`, review the warning, confirm with `Y` and exit with `0` after checking status. Verify route hashes, Funnel permissions and HTTPS authentication. For unexpected results, use `2` then `Y` to close this route and recheck. Closing the route keeps the local service running.

```bash
"$PY" -E -s -B bridge/manage.py
"$PY" -E -s -B bridge/manage.py --status
"$PY" -E -s -B bridge/smoke.py --https
```

Mac 上的 HTTPS 成功仍需在设备网络实测。额外的 `public_check.py --public-dns` 会向公共 DNS 发送主机名，本流程不需要该操作。

An HTTPS pass on the Mac still requires verification on the device network. The optional `public_check.py --public-dns` discloses the hostname to public DNS. It is unnecessary for these steps.

## 7. 设备安装与 USB 配对 / Firmware installation and USB pairing

先按厂商 Vibe Mode 流程保存共享 Wi-Fi 设置。使用稳定电源和 USB 数据线。确认目标是可恢复的 `esp-mosaico` 板，设备独占、在线、状态新鲜、无其他更新在途。留存原固件信息、分区清单、必要备份与已有崩溃证据。未初始化、异常或无法辨认时走厂商恢复流程，禁止盲写、整片擦除或覆盖恢复区。

Save shared Wi-Fi settings in Vibe Mode first. Use stable power and a USB data cable. Confirm a recoverable `esp-mosaico` board, exclusive ownership, a fresh live endpoint and no outstanding update. Preserve original firmware details, partition inventory, backups and existing crash evidence. For a blank, unhealthy or ambiguous target, follow vendor recovery instructions. Avoid raw flashing, full-chip erasure and recovery overwrites.

### 7.1 写入前 / Before writing

以下使用缓存中的官方 `mosaico.py`。外部 ESP-Iris CLI 未随本仓库提供。先查看本机帮助和厂商操作流程，按该版本列出设备、核对并认领唯一 USB 端点。版本间的发现、认领和更新参数可能不同。不要猜测设备 ID 或自动选择第一台。

Use the cached official `mosaico.py`. The external ESP-Iris CLI is not shipped here. Check its help and the vendor procedure for listing devices and claiming the single verified USB endpoint. Discovery, claim and update flags can vary. Never guess an ID or automatically select the first device.

```bash
( cd "$WS" && python3.12 -B mosaico.py iris --help )
( cd "$WS" && python3.12 -B mosaico.py iris system-update --help )
shasum -a 256 "$BUNDLE"
```

在上述框架版本中，可用以下命令查看端点。确认只有一台目标设备，替换占位符再认领其 USB 端点。不要公开命令输出。

The reference CLI supports the following discovery and claim commands. Identify a single target and replace the placeholder with its verified USB endpoint before claiming. Keep the output private.

```bash
( cd "$WS" && python3.12 -B mosaico.py iris list --project projects/jesnieco --details --json )
USB_ENDPOINT="replace-with-verified-usb-endpoint"
( cd "$WS" && python3.12 -B mosaico.py iris claim --project projects/jesnieco --endpoint "$USB_ENDPOINT" --json )
```

确认包摘要匹配第 2 节。用真实 USB 设备 ID 替换下方占位符，在**刷机前**记录原始状态。`original.json` 只作为身份与启动基线，不是固件备份。每次新升级应先单独归档已有的基线。以下使用防覆盖写入。出现空文件、设备切换或不一致时停止，保留现场。

Match the hash from section 2. Substitute the verified USB ID and record the original status **before updating**. `original.json` records identity and boot state only. It does not back up firmware. Archive an earlier baseline separately before a new upgrade. The block below prevents overwrites. Stop and preserve evidence if output is empty, the target changes or checks disagree.

```bash
ID="replace-with-verified-usb-device-id"
(
  set -C
  cd "$WS" || exit 1
  python3.12 -B mosaico.py iris device-status --project projects/jesnieco \
    --device-id "$ID" --inventory --json > "$CHECKS/original.json"
) && "$PY" -I -B - "$CHECKS/original.json" "$ID" <<'PY'
import json, sys
from pathlib import Path
d = json.loads(Path(sys.argv[1]).read_bytes())
dev = d["device"]
assert d["ok"] and d["device_id"] == sys.argv[2] and d["boot_id"]
assert len(d["inventory"]["partition_table_sha256"]) == 64
assert not dev["stale"] and dev["board_id"] == "esp-mosaico"
assert "usb" in str(dev["transport"]).lower() or dev["endpoint"].startswith("usb:")
print("USB baseline verified")
PY
```

### 7.2 系统更新 / System update

使用官方 `system-update` 对选定设备安装第 2 节的完整 `.irisfw` 包。该包包含 UI 资源。仅在本机帮助明确支持下列参数、确认包与设备及现有 Vibe Mode 兼容后，才可运行此命令示例。此处命令格式未经真机验证。

Use the vendor's `system-update` to install the full `.irisfw` from section 2, including UI assets. Use the following example only after local help confirms these flags and you verify compatibility with the device and existing Vibe Mode. The example has not been exercised against hardware.

```bash
( cd "$APP" && python3.12 -B "$WS/mosaico.py" iris system-update \
    --bundle "$BUNDLE" --device-id "$ID" --json )
```

写入期间保持连接。超时、掉线或执行结果不明时，先按厂商流程查询操作状态和设备清单，不重复提交。等待同一设备以正常模式重新上线，核验启动 ID 已改变、应用名为 Jesnieco、版本与 [CMakeLists.txt](../firmware/CMakeLists.txt) 一致、健康状态正常且无新增崩溃。

Keep the device connected. On timeout, disconnect or ambiguous completion, check the vendor's operation status and inventory before considering another attempt. Wait for the same device to return in normal mode. Verify a changed boot ID, Jesnieco as the application, the version in [CMakeLists.txt](../firmware/CMakeLists.txt), healthy lifecycle and no new crashes.

```bash
python3.12 -E -s -B bridge/device.py identify
```

### 7.3 配对 / Pair

检查通过后，仅在首次配对或主机名、设备密钥变更时运行 `pair`。它经 USB 将设备密钥与本机 `.ts.net` 名称写入设备，替换已有配对。不要手工打印或复制 RPC 载荷。`state` 读取状态，确认 `wifi` 已连通。配对不设置 Wi-Fi 或 PIN。

After verification, run `pair` only for initial enrollment or a changed hostname or device key. It sends the device key and this Mac's `.ts.net` name over USB and replaces prior pairing. Keep the RPC payload private. Read `state` and confirm `wifi`. Pairing does not set Wi-Fi or a PIN.

```bash
python3.12 -E -s -B bridge/device.py pair
python3.12 -E -s -B bridge/device.py state
```

[设备助手](../bridge/device.py) 依赖真实的刷机前记录。缺少记录时不要伪造启动 ID，也不要为绕过检查而重刷。请按官方维护方式核对设备，先解决身份与记录问题。

The [device helper](../bridge/device.py) depends on a genuine pre-update record. Never invent a boot ID or reinstall just to bypass a check. Use the vendor's maintenance workflow to resolve missing identity records first.

## 8. 设置 PIN 与验收 / PIN and acceptance tests

仅当本人持有已配对设备时，从仓库根目录开启一次设置窗口。在 **10 分钟内** 只在设备屏幕上输入两遍自选的 **6 位数字 PIN**。已有 PIN 时工具不会显示或覆盖。不要使用旧手机授权入口。

With the paired device in your possession, open the enrollment window from the repository root. Within **10 minutes**, enter your chosen **six-digit PIN twice on the device only**. The tool cannot show or replace an existing PIN. The old phone approval route is retired.

```bash
zsh -f './Hermes PIN 设置.command'
```

| 检查 / Test | 通过标准 / Expected result |
| --- | --- |
| 解锁 / Unlock | 解锁后可进入主页。手动锁定或重启后需要重新输入 PIN，空闲约 15 分钟也会锁定。 Home opens after unlock. Manual lock, reboot or about 15 minutes of inactivity requires authentication again. |
| 语音 / Voice | 按住 AI 键，用中文问“两加三等于几”，松开。确认屏幕和扬声器都回答“五”。 Hold the AI key for a short Mandarin question, release, then check both the on-screen and spoken answer. |
| 看板 / Dashboards | 左滑依次检查 Token、订阅额度、AI 工作中心，主页右滑可直达工作中心。比对同一时间的源应用。 Swipe left through Token, quotas and Work Center, or right from home to Work Center. Compare against the corresponding source apps. |
| 相机（可选） / Optional camera | 先看本地预览，拍摄无敏感内容的画面，确认定格，单独点上传后核对分析。 Check the local preview, capture a harmless image, confirm the still and explicitly upload it for analysis. |
| 审批 / Approvals | 在原应用核对待办。不要用真实高风险动作验证审批。若 Hermes 弹出原生审批，核对内容后自行决定。 Review work items in the originating app. Avoid consequential test actions. Only respond to a native Hermes approval after reviewing it. |

Token 与订阅额度依赖 iCloud Drive 的 `Token Monitor/sync-v1` 快照，日用量按 `Asia/Shanghai` 计算。工作中心按可用本机应用和状态来源展示。T3 远程状态还需要本机 T3 服务、`/opt/homebrew/bin/t3` 及已有的关联环境。未接入、未同步或不可用不等于零。授权在相应应用中完成。

Usage and quota data depend on Token Monitor's iCloud Drive `sync-v1` snapshots. The daily usage boundary is `Asia/Shanghai`. Work Center depends on available local apps and their state. T3 remote monitoring also requires the local T3 server, `/opt/homebrew/bin/t3` and linked environments. Missing or stale data cannot establish a zero balance. Resolve pending approvals in their source app.

### 旧版工具 / Legacy diagnostics

`bridge/owner_*`、`phone.py`、`legacy_voice.py` 和 `compressed_check.py` 保留供协议回归参考。当前安装器不部署旧手机审批服务。公开版不携带原部署的信任摘要。内置 PCM 是合成的双音信号，仅用于编解码测试，不能用它判断语音识别效果。请按上表用本人现场说话验收语音。

The older phone approval and voice diagnostic code is retained for regression reference. The installer omits those services. Deployment-specific trust digests are not shipped. The bundled two-tone PCM tests the codec only. Use live speech as described above to check transcription.

## 9. 更新、回退与排查 / Updates, rollback and diagnosis

在空闲时操作。先关闭由本项目开放的公网入口，私下备份配置和原服务，确认新版本构建与检查通过。复用已验证的私有环境。更新或回退会重启服务，中断会话，需重新解锁。下方是**二选一**的操作。

Schedule maintenance when idle. Close the project's public route, back up the current service and configuration privately, and verify the new build and tests. Reuse the validated environments. Updates and rollback restart the service, interrupt the session and require another unlock. **Choose one** of the following actions.

**更新桥接 / Update the bridge**

```bash
"$PY" -E -s -B bridge/install_local.py --update
```

**仅回退桥接代码 / Restore previous bridge code only**

使用更新时打印的 `Previous service code` 目录名替换占位符。快照不含环境、密钥、模型、PIN、设备固件或网络配置。

Replace the placeholder with the exact snapshot basename printed after `Previous service code`. It excludes environments, credentials, models, PIN, device firmware and network settings.

```bash
"$PY" -E -s -B bridge/install_local.py --rollback "bridge-rollback-xxxxxxxx"
```

重新执行本机测试。需要恢复公网入口时沿用已核对的基线并复查 HTTPS，最后再做设备验收。不要把私有运行目录、域名、设备标识、截图、录音、日志或崩溃转储上传到问题单。

Repeat the loopback checks. If restoring public access, reuse the verified baseline and retest HTTPS before repeating device acceptance. Keep runtime files, hostnames, device identifiers, screenshots, recordings, logs and crash dumps out of public issues.

| 症状 / Symptom | 优先排查 / First checks |
| --- | --- |
| 构建失败 / Build fails | 核对固定 IDF 提交、工具目录、子模块和两个摄像头补丁，再看缓存中的 `doctor.log` 和 `reconfigure.log`。 Verify the SDK revision, tools, submodules and both camera patches, then inspect those local build logs. |
| 本机测试失败 / Local test fails | 核对当前 GUI 用户、端口、Swift 工具、文件权限、语音清单和 LaunchAgent。 Check the GUI user, listener, Swift tools, file modes, TTS manifest and LaunchAgent. |
| 设备无法连接 / Device offline | 查 `state`、Vibe Mode 共享网络、DNS、NTP、HTTPS 证书、主机名和配对。 Check those items and route reachability from device Wi-Fi. Keep TLS verification enabled. |
| PIN 频繁失败 / PIN rejected | 屡次错误会触发冷却，等待后由本人重试。 Repeated failures trigger a cooldown. Wait before retrying personally. |
| 能解锁但无法对话 / Unlock works, voice fails | 逐项检查本机转写、Hermes Gateway 和离线合成。执行结果不明时先查 Hermes 原会话。 Test transcription, gateway and TTS separately. If an action's outcome is unknown, inspect the original Hermes session before resubmitting. |
