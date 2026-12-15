![Jesnieco · ESP-Mosaico + Hermes](docs/images/jesnieco.svg)

<p align="center"><a href="README.md">English</a> · <strong>简体中文</strong>　 |　 <a href="docs/SETUP.md">安装与验收</a> · <a href="LICENSE">个人使用许可</a></p>

# Jesnieco

**把你自己的 Hermes 放到桌面小屏上。** 按住 AI 键就能说话，遇到看不懂的东西可以拍下来问。等助手工作时，瞟一眼屏幕就知道谁在等你确认、谁刚交了结果。Mac 运行桥接服务，ESP-Mosaico 负责显示、收音、播放和扩展模块。

**1.9.0** · ESP32-S31 · Apple Silicon Mac · 中文界面与普通话交互 · 源码可见，供个人非商业自用

| 主页 | 今日 Token | AI 订阅额度 | AI 工作中心 |
|:---:|:---:|:---:|:---:|
| ![桌面精灵和待处理提醒](docs/images/home.png) | ![当日用量、来源和近七天趋势](docs/images/usage.png) | ![剩余额度、进度线与重置倒计时](docs/images/quota.png) | ![待授权、待输入和中断任务](docs/images/work-center.png) |

*配图来自固件模拟器，任务、金额和图片均为演示数据。左滑依次切换四页，从主页右滑可直达工作中心。*

## 现在，哪些事需要你？

假设 Codex 写完了代码，正在等你授权提交，另一位助手刚给出了结果。点 **待处理** 看卡在哪一步，点 **待查看** 找还没读的结果。点进详情能看到下一步，授权仍在原应用里完成。

<table>
<tr><td width="25%"><img src="docs/images/agents.png" alt="本机检测到的助手和 T3 远程连接覆盖情况"></td><td width="25%"><img src="docs/images/approval.png" alt="授权提示引导用户回到原助手"></td><td width="50%">
<strong>看过之后，提醒怎么消失？</strong><br><br>
有原生已读回执的助手，以原应用为准。没有回执时，打开新完成任务的详情可以清除本地提醒。<br><br>
设备清醒时可用灯效和横幅提醒。收到通知不会开启麦克风，也不会替你批准操作。
</td></tr>
</table>

- **助手状态**　适配 Codex、Grok Bot、Hermes、T3 Code、Gemini、Muse、DeepSeek 和 Antigravity。列表按环境变化。检测到应用不代表能读到任务，T3 的分数表示已同步的关联环境数与总数。
- **用量和额度**　读取 Token Monitor 已同步到 iCloud Drive 的快照。竖线表示本周期剩余时间占比。假如还剩 60% 的时间，额度只剩 30%，就会提示消耗偏快。没有固定重置周期的余额直接显示金额。看板无需替你登录模型提供商。
- **语音对话**　按住实体 AI 键说话。锁屏后隐藏回复，解锁后可继续仍由 Mac 保留且有效的请求。网关进程退出或凭据过期时，可能无法恢复。

## 拍完就可以移开镜头

| 1 · 实时取景 | 2 · 拍照确认 | 3 · 上传分析 |
|:---:|:---:|:---:|
| ![本地取景框里的模拟帆船](docs/images/preview.png) | ![定格后可以选择重拍或上传](docs/images/review.png) | ![模拟器显示对帆船画面的回答](docs/images/answer.png) |
| 预览画面只在设备上显示。 | 快门定格这一帧，随即关闭相机。 | 点「上传分析」才将这张 JPEG 发到你的 Mac。 |

上传前随时可以重拍或取消。摄像头装在左侧插槽。可选交互板提供双触摸、人体感应唤醒、环境光调节和六颗灯。传感器不会解锁设备，也不会延长 PIN 会话。

## 先在 Mac 上试跑

从仓库的 **Code** 按钮克隆项目，在终端进入仓库根目录。准备 Apple Silicon Mac、Python 3.12 和 Xcode 命令行工具，即可先跑隔离测试。测试用临时数据模拟 Hermes、凭据和模型请求，不配对设备、不安装常驻服务，也不开放公网入口。

```bash
python3.12 -m venv .venv
.venv/bin/python -m pip install -r bridge/requirements.txt
bash scripts/test_bridge.sh .venv/bin/python
```

要构建固件，请先按[安装与验收指南](docs/SETUP.md)准备同级的 [ESP-Mosaico 框架](https://github.com/esp-mosaico/esp-mosaico-vibe)、指定版本的 ESP-IDF、ESP-Iris 和工具链。然后从仓库根目录运行以下命令。

```bash
bash scripts/build.sh
JESNIECO_PYTHON="$PWD/.venv/bin/python" bash scripts/check.sh
python3.12 -B checks/ui/dashboard_sim.py team camera interaction
```

构建会在本机缓存生成系统更新包。以上命令不会刷机。安装前请核对设备型号、启动状态和分区布局。

## 接入你自己的 Hermes

| 组件 | 需要你准备的内容 |
| --- | --- |
| [设备固件](firmware/README.md) | 已具备可用 Vibe Mode 的 ESP-Mosaico、USB 数据线和 Wi-Fi。 |
| [Mac 桥接服务](bridge/pin_server.py) | 自己正在运行的 [Hermes](https://github.com/NousResearch/hermes-agent) 网关，提供兼容的本机控制接口。模型、工具及审批策略沿用你的设置。 |
| [语音与视觉](bridge/model_config.py) | 本机语音识别和看图接口、私有密钥和模型名。另备[本地语音合成模型及有权使用的参考音](voice-samples/README.md)。 |
| [三块看板](bridge/work_center.py) | 按需接入本机应用、已有的 T3 关联环境和 Token Monitor 同步快照。语音对话不依赖用量看板。 |
| [精灵美术资源](firmware/components/app_hello/pet_data/README.md) | 已附带 57 帧动画，直接可用。也可以从代码重新生成，无需上传照片。 |

**开启远程连接前请留意**　固件需要已配对、以 `.ts.net` 结尾的 HTTPS 域名。指南里的 Tailscale Funnel 会把桥接服务开放到公网。本机测试阶段请保持关闭。语音转写文本可能由 Hermes 发往你配置的模型服务，请先核对工具权限和数据处理方式。密钥、PIN、设备编号、私人录音和实机截图都应保存在仓库外。

## 使用许可

Jesnieco 原创部分采用[个人非商业使用许可 1.0](LICENSE)。可以学习、私下修改、编译并在自己的设备上运行。**未经权利人事先书面许可，禁止商用及再分发，包括改版固件和预装设备。** 欢迎分享原仓库链接。GitHub 条款赋予的站内查看及 Fork 等权限仍然有效。

本项目采用源码可见方式发布。标有 Apache-2.0 的文件、字体和其他上游内容继续沿用各自许可，详见[许可与来源](NOTICE)和 [Apache-2.0 全文](LICENSES/Apache-2.0.txt)。
