![Jesnieco · ESP-Mosaico + Hermes](docs/images/jesnieco.svg)

<p align="center"><strong>English</strong> · <a href="README.zh-CN.md">简体中文</a>　 |　 <a href="docs/SETUP.md">Setup guide</a> · <a href="LICENSE">Personal use license</a></p>

# Jesnieco

**A desk companion for your own Hermes agent.** Hold the AI key to talk, point the camera at a question, or glance at the screen to see which assistant is waiting for you. Your Mac runs the bridge. The ESP-Mosaico handles the display, microphone, speaker and optional modules.

**1.9.0** · ESP32-S31 · Apple Silicon macOS · Mandarin voice and device UI · Source available for personal, noncommercial use

| Home | Token usage | Quotas | Work Center |
|:---:|:---:|:---:|:---:|
| ![Connected companion and pending actions](docs/images/home.png) | ![Daily totals and a seven-day usage chart](docs/images/usage.png) | ![Quota windows with pace marks and reset times](docs/images/quota.png) | ![Tasks waiting for permission or input](docs/images/work-center.png) |

*Screens from the firmware simulator with fictional tasks, amounts and images. Swipe left through the four pages. Swipe right from Home to jump to Work Center.*

## What needs your attention?

Suppose a coding task needs approval and a second assistant has returned an answer. Open **待处理** to see the blocked task or **待查看** to read the new result. Tap a row for context. Resolve the approval in the original app.

<table>
<tr><td width="25%"><img src="docs/images/agents.png" alt="Detected assistants and T3 coverage"></td><td width="25%"><img src="docs/images/approval.png" alt="Authorization stays in the original app"></td><td width="50%">
<strong>Two kinds of unread state</strong><br><br>
A native unread badge stays under the source app’s control. For sources without receipts, opening a newly completed item can clear the local reminder.<br><br>
The optional LED and banner can call attention to changes while awake. A notification never starts recording or approves an action.
</td></tr>
</table>

- **Agent activity.** Adapters cover Codex, Grok Bot, Hermes, T3 Code, Gemini, Muse, DeepSeek and Antigravity. Available apps, readable task state and remote coverage vary. T3’s fraction describes linked environments. Detection alone does not establish task status.
- **Usage and quota.** The bridge reads existing Token Monitor iCloud Drive snapshots. The vertical line marks the fraction of time left in the current window. If 60% of the time remains but just 30% of the quota remains, usage is ahead of pace. A balance without a reset schedule is shown as money. The dashboard does not sign into providers.
- **Conversation.** Hold the physical key to speak. A locked screen hides the response. After unlocking, an eligible pending turn can resume while the Mac still holds it. A lost gateway process or expired ticket can prevent recovery.

## Take the photo, then put the camera down

| 1 · Frame | 2 · Review | 3 · Ask |
|:---:|:---:|:---:|
| ![Local viewfinder with a synthetic sailboat](docs/images/preview.png) | ![Frozen frame with retake and upload buttons](docs/images/review.png) | ![A simulated spoken description of the scene](docs/images/answer.png) |
| Preview stays on the device. | The shutter freezes a frame and closes the camera. | Tap **上传分析** to send just that JPEG to your Mac. |

Retake or cancel before uploading. The camera module goes in the left slot. The optional interaction board adds touch pads, motion wake, ambient dimming and six LEDs. Sensor input cannot unlock a device or renew a PIN session.

## Start with a host test

Clone this repository from **Code** and open its root in Terminal. On an Apple Silicon Mac with Python 3.12 and Xcode Command Line Tools, try the isolated bridge tests first. They use fixtures for Hermes, credentials and model requests. This does not pair a device, install a login service or open an Internet route.

```bash
python3.12 -m venv .venv
.venv/bin/python -m pip install -r bridge/requirements.txt
bash scripts/test_bridge.sh .venv/bin/python
```

For the full build, follow [Setup and verification](docs/SETUP.md). Prepare the [ESP-Mosaico framework](https://github.com/esp-mosaico/esp-mosaico-vibe) alongside this checkout, the pinned ESP-IDF checkout, ESP-Iris and the target toolchain. Then run from the repository root.

```bash
bash scripts/build.sh
JESNIECO_PYTHON="$PWD/.venv/bin/python" bash scripts/check.sh
python3.12 -B checks/ui/dashboard_sim.py team camera interaction
```

The build creates a local system-update bundle. These commands do not flash hardware. Verify the board, boot state and partition layout before any installation.

## Connect your own Hermes

| Component | What you provide |
| --- | --- |
| [Device firmware](firmware/README.md) | ESP-Mosaico with working Vibe Mode, USB data cable and Wi-Fi. |
| [Mac bridge](bridge/pin_server.py) | Your own running [Hermes](https://github.com/NousResearch/hermes-agent) gateway with compatible local control APIs. Its model, tools and approval policy are yours. |
| [Speech and vision](bridge/model_config.py) | Local transcription and image endpoints on loopback, private credentials and model IDs. Supply a [local TTS model and an authorized voice reference](voice-samples/README.md). |
| [Dashboards](bridge/work_center.py) | Optional local app data, existing T3 links and Token Monitor sync snapshots. Voice does not require a Token Monitor account. |
| [Artwork](firmware/components/app_hello/pet_data/README.md) | A ready-to-use seed spirit with 57 animation frames. Regenerate it from code without a photo. |

**Before enabling remote access.** The firmware expects a paired HTTPS hostname ending in `.ts.net`. The supplied Tailscale Funnel workflow exposes the bridge to the public Internet. Keep that step off during local testing. Voice transcripts can reach the provider configured in Hermes. Check its permissions and data policy. Keep keys, PINs, device IDs, personal recordings and real screenshots outside the repository.

## License

[Personal Noncommercial License 1.0](LICENSE) covers the original Jesnieco materials. You can study, privately modify, build and run them for yourself. **Commercial use and redistribution, including modified builds or preloaded devices, require prior written permission.** Share a link to the project. GitHub platform rights, including on-site forks, remain intact.

Files marked Apache-2.0, fonts and other upstream materials retain their separate terms. See [NOTICE](NOTICE) and [Apache-2.0](LICENSES/Apache-2.0.txt). This is a source-available project.
