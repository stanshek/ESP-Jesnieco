# Jesnieco · ESP-Mosaico

This application turns the physical AI key into a push-to-talk button.
[app_assistant](components/app_assistant/README.md) coordinates the key, UI,
[ES8311](components/app_voice/README.md), [Wi-Fi and HTTPS](components/app_link/README.md).
The Mac runs the separate Bridge voice service in the sibling bridge directory.
The GSP scene and portable display controller run on both PC and ESP-Mosaico.

## Jesnieco 1.9.0

Swipe left through home, Token Monitor, subscription quotas and the work
center. Swipe right from home for direct access to the work center. Four
dots indicate the current page. Inspect pending actions, unread results
and detected assistants. Only viewing a new completion without a native
receipt can clear a local reminder. Authorization stays in the original app.
The quota view compares remaining quota and time in each reported window.
The T3 fraction counts synchronized linked environments. It excludes the
local host. The first refresh can precede the remote responses. An optional
LED cue and a short banner group changes while the device is awake.
No notification opens the microphone or responds to an approval.

The [optional interaction board](components/app_interaction/README.md)
adds two pads, PIR greeting, ambient shading and six local status LEDs.
The solo companion rests after 120 seconds of inactivity or 12 seconds
in low light. Sleep is a UI state. Touch, light and motion never renew
the PIN session. All 57 animated frames and sleep show the standalone sprite.
Opening the [camera](components/app_camera/README.md) shows a live local preview.
Startup timeout recovery reopens the sensor once after a clean release.
During preview a stalled capture stream can restart before the next frame.
Wait for the frozen review before moving the lens away.
Persistent errors identify the failed step and include a numeric code.
Shutter freezes a single frame and closes the camera. Only a separate upload
action on that still sends a JPEG to Bridge for local image analysis.
Upload and continuation errors show the failed step or HTTP status for
eight seconds. Read the USB health counters before taking another action.
See the [setup guide](../docs/SETUP.md) to connect the device to your own
Hermes installation. The firmware accepts only a paired `.ts.net` hostname.
The device's Wi-Fi network must be able to resolve that name and reach the
bridge over HTTPS with a valid certificate for the paired name.

The PIN keypad gives one light pulse when a digit is accepted or when erase
or clear removes input. Setup, confirmation and unlock use the same feedback.
This release retains the 1.8.1 partition table. The three dashboards
share a persistent PSRAM worker and allow 20 seconds for each request.
Transient read errors can resume on the same connection within that budget.
The onboard panel queues up to two SPI chunks to limit internal DMA memory
use during full-screen updates. Use the 1.9.0 system update bundle with the
existing Vibe Mode.

After speech stops you can swipe from a completed answer in either direction.
Returning home restores the same answer page, or the idle companion if
the answer has expired. Short and long
horizontal swipes are reserved for panel navigation.
The dashboards need the matching bridge service. Only a live PIN session
can read them. Usage polls do not start a conversation or renew the session.

A local animated companion reacts to touch and voice states. The [animation
controller](components/app_hello/README.md) uses the original sprite timing.
The PIN and gateway contract stays compatible with the 1.1.0 service.

Boot and manual lock require the six-digit touchscreen PIN. The initial setup
window is opened locally on Bridge. The device has a RAM-only session and
locks after 15 minutes of inactivity. Use the upper right lock button at any
time. Only Hermes native approvals produce an approval view. The application
does not collect system passwords. See the [setup guide](../docs/SETUP.md).

## Development

Use the workspace gateway and the verified USB device ID. Keep original firmware,
device identity, recovery, saved IDEA data and Wi-Fi settings intact. Follow the
[setup guide](../docs/SETUP.md) for device checks and installation. Avoid the
generic flash commands printed by IDF.

After preparing the SDK and the project virtual environment in the [setup guide](../docs/SETUP.md), run these commands in the [project root](../README.md).

```sh
bash scripts/build.sh
JESNIECO_PYTHON="$HOME/Library/Application Support/Jesnieco Voice/env/bin/python" bash scripts/check.sh
python3.12 -B checks/ui/dashboard_sim.py team camera interaction
```

The build stages this folder under `projects/jesnieco` inside a local copy of
the sibling official framework. CMake and IDF component paths resolve in
that staging layout. Make all source edits here. The resulting complete
package is `projects/jesnieco/build/Jesnieco-system-update.irisfw` in the cache.

Use system-update for new apps, layouts or changed assets. App-update applies
only to code changes with an identical complete partition table and resources.
Set the shared Wi-Fi network in Vibe Mode. At startup the station loads it via
app_config_load_wifi, starts in RAM-only mode and clears transient credentials.
An unset network leaves USB and the screen available for setup. Enroll the
separate application key locally with the paired USB device. Never put the
device key, the oMLX key or the endpoint into a build, UI, example or log.

## Components

- `components/app_camera` owns the left-slot camera during a single capture.
- `components/app_interaction` owns the optional board and publishes snapshots.
- `components/app_config`: device-side shared configuration reads from Vibe Mode.
- `components/app_hello`: portable UI behavior and private controller state.
- `components/app_usage`: TOK2 usage and AIC3 work center and quota decoders.
- `components/app_display`: BSP-to-GSP display and optional touch policy.
- `main`: device startup and dependency composition only.
- `components/app_hello/host`: desktop adapter and its separate CMake build,
  reusing the same controller and public header; excluded from the ESP32 build.
- `components/app_hello/ui/main.json`: authored scene; generated bindings and bundles stay in the build.

`project sim` discovers a unique scene under `components/*/ui/main.json` (or the
older root `ui/main.json`). With multiple scenes, select one using `--scene PATH`,
relative to the project. This previews only that scene; omit `--scene` to run the
PC backend and its compiled application behavior.

The composition root starts Iris, the display, the voice assistant and then the optional board.
The assistant calls app_voice, app_link and app_hello. app_link is the only
consumer of app_config. Each component owns its private state.

When adding behavior, keep `main` as a composition root. Add cohesive `app_*`
components only for independent responsibilities, declare public/private CMake
dependencies explicitly, and keep the graph acyclic. Avoid cross-module globals;
pass handles, context and value snapshots. Keep each public API comment within
three lines, describing its purpose and key preconditions/results. Put detailed
ownership, lifecycle, threading and timeout contracts in the component README;
document units and ranges beside fields.
Third-party dependencies retain upstream names. Pins and workspace overrides live
in `main/idf_component.yml` and the root CMake configuration. Apply local patches
in a dedicated dependency checkout and select it with `override_path`; never edit
`managed_components/` in place.

The repository includes an optional `firmware/.pre-commit-config.yaml`.
See [quality checks](tools/quality/README.md) for setup from the repository root.
The `tools/quality/policy.json` prefix rule checks local application component names.
Architecture and API semantics also require code review; formatter/static-analysis
success alone does not establish those contracts.
