# Jesnieco display controller

The app keeps the template's `app_hello` API and component name. The same
controller renders the 480 × 480 RGB565 display on ESP-Mosaico and in the
native Host preview. It owns one periodic GSP timer and a latest-update
mailbox protected by a pthread mutex. It depends on ESP-GSP, pthread and
private bindings generated from `ui/main.json`. The device application
owns the physical key, network, capture, playback and status transitions.
The four waveform frames indicate activity and do not measure microphone level.

## Companion

The home scene has a solid background, with the connection status, a camera
button, a lock control, an animated face, and a small voice cue. No name
or decorative wallpaper is rendered. The same GSP pointer observer, position
setter and borrowed QOI assets run on the board and host. See
[resource packing](pet_data/README.md) and [motion timing](pet_motion.c).

The geometric mascot has nine animation sequences. The old wave slots now show a nod
using four unobstructed head poses. Ready uses idle, plus
periodic nods, jumps and short round-trips. Single taps trigger a nod on
release. A second tap within 340 ms, a 700 ms hold or a vertical stroke
triggers a jump. Horizontal motion belongs exclusively to panel navigation.
The companion never follows the finger or reacts on touch-down. Local gestures never
send audio or approve actions. Waiting is used when listening, running when
thinking, nodding during speech, review after a reply and failed on error.
Role changes, locking and approvals preempt idle interaction. Decoding runs
only while visible, with at most one outstanding borrowed image per instance.
The decoder completion ticket can safely outlive the controller.

## AI work center

Swipe right from home to open the work center. Swipe left to go home or
right for quotas. The fourth home dot indicates updates. Switch tabs to
inspect pending actions, unread results or detected assistants. Vertical
swipes paginate. Only a successful detail render for a new completion
without a native receipt queues its ID. The next request sends it to
Jesnieco, leaving the original application unchanged. Lock clears this queue.
The quota page compares remaining percent against the time marker, suppresses
stale alerts and displays wallet balances separately.
See [AIC3](../app_usage/README.md) for the fixed-size input.

The home banner groups changes for 90 seconds and shows the top two active
categories for 6.5 seconds. A new wait or failure can preempt lower priority
activity. The four top LEDs use amber, red, green or blue for attention,
failure, completion or running. A new pending identity set can trigger an
update at an unchanged count. The event digest excludes clocks and ages.
During sleep, changes accumulate until the next normal wake. Opening the panel
clears the banner indicator only. Lock clears the snapshot and rejects late responses.

## Interaction board

One [sampling task](../app_interaction/README.md) calls
`app_hello_environment` with a value snapshot, receiving the most recent
six RGB values by copy. Closed or changing PIN states return black.
The GSP tick consumes the latest sample, dropping observations after
one second without fresh data. A disconnected board returns the UI to
ordinary behavior. No other worker should call the exchange concurrently.

Two consecutive observations confirm a press or movement. Entering a
view seeds held inputs without replaying them. Only the unlocked home
responds. The upper pad triggers a nod with a pink heart, the lower pad a jump.
After 45 s of quiet, a new motion edge plays a running greeting. Light
levels at or below 12 or at or above 22 must persist for 1500 ms to
change the dim state. The dim overlay is local to the companion. In dim
mode the RGB values are quartered. Sleep replaces the animation with a
static illustration after 120 s of quiet, or 12 s in dim mode. A screen
touch, either pad, motion or a transition back to bright wakes it.

These inputs never enter the authentication, approval, voice, or session
renewal paths. Run `python3.12 -B checks/ui/dashboard_sim.py interaction`
after building from the [development root](../../../README.md) to feed
synthetic samples to the native host.

## Camera preview and analysis

Only the unlocked, awake ready view exposes the camera. The worker takes
one OPEN event, publishes `preview` and supplies packed native RGB565
frames (240 × 320, 480 bytes per row) to `app_hello_camera_frame()`.
It can publish the first frame immediately. Each call copies 153,600
bytes before returning, so the worker can reuse its storage. Large
allocations use the device's PSRAM-backed malloc. The latest frame
replaces any unsubmitted copy. Only the GSP thread submits to the Canvas
and each accepted copy remains immutable until the release callback
erases and frees it. The UI never owns a JPEG.
The worker reads `app_hello_camera_error()` on exit. A rejected canvas or a
failed allocation has its own error code. A normal cancel clears it. The
next OPEN clears stale errors before publishing another preview.

SHUTTER requests a single photo. The worker closes the camera and
publishes `review`. The view keeps the final preview frame on screen.
RETAKE starts a fresh preview after discarding the old image. Only
UPLOAD authorizes sending the photo for model analysis. The worker then
publishes `reading`, followed by a reply or error. The shutter and
review controls each require a visible frame and a 400 ms guard.
After a recovered stream stall, publishing `preview` again clears a pending
shutter and restarts the guard, even if the live layer never disappeared.
The worker enforces separate 45 s limits on preview and review.

Swipes, pet input and board sensors cannot trigger camera actions.
The lock stays above both views. Cancellation overrides queued actions,
including a tap waiting for the worker. Read `app_hello_camera_cancelled()`
before capture or upload and during camera I/O. The worker returns to
ready on cancellation or timeout. A lock or any other view clears queued
frames and stops the Canvas. The native host uses synthetic frames only.

## Token dashboard

Unlocked ready, reply and more views accept a page swipe after speech stops.
Start below the top 76 px and outside the paging and continuation controls.
Once horizontal travel exceeds vertical travel and reaches 3 px (touch
jitter tolerance), cancel pending companion input and reserve that contact
for navigation. The first horizontal direction determines the next page
on release, even after reversal. A vertical stroke recognized first at 16 px keeps its axis.
A (0,0) release uses the last held sample. Swiping
back restores the same answer page and controls. When a final answer expires
while reading usage, its ready update replaces the return destination and
preserves the dashboard ticket. A voice, approval or lock transition
invalidates the ticket and closes the dashboard.

The unlocked root contains four opaque sibling pages and one shared lock.
Swiping left cycles through home, Token Monitor, quotas and AI 工作中心. Swiping right
reverses the order. One GSP transaction hides the outgoing page and shows
the incoming one. A failed switch keeps the previous page visible and
preserves unread activity until the retry succeeds. Only the
PC adapter uses consecutive hide and show calls because the 1.5.1 simulator
bridge lacks the batch API. The controller rejects answer button events while
the dashboard is selected, including during a retry of a rejected transaction.

The worker calls `app_hello_take_usage()` and completes each nonzero ticket
once with `app_hello_usage_result()`. One snapshot from app_usage is copied
under the mailbox mutex. Only GSP renders it. Initial reads poll after 4 s
while pending, stale and error states retry after 30 s and fresh results
after 60 s. A current unauthorized result masks the UI and requests a lock.
No worker may outlive its controller. For the native host set
`HERMES_SIM_STATE=ready` and `HERMES_SIM_USAGE` to one of `sample`, `tools`,
`partial`, `empty`, `missing`, `loading`, `error` or `legacy`, then swipe.

## Use

```c
app_hello_handle_t controller = NULL;
esp_gsp_err_t err = app_hello_create(ui, &controller);
if (err == ESP_GSP_OK) {
    app_hello_status(controller, "pin", NULL);
    /* The worker must verify the submitted PIN before unlocking. */
}
```

| Worker state | Display |
| --- | --- |
| `pin_set` | Create a six-digit PIN, repeat it, start again if entries differ |
| `pin`, `pin_error` | Unlock keypad or retry after a failed attempt |
| `pin_busy`, `pin_wait` | Disable input during verification or cooldown. For `pin_wait`, supply remaining seconds as decimal digits |
| `pin_blocked` | Disable input and show the supplied short explanation, up to 80 characters |
| `wifi`, `check`, `ready` | Connecting, checking the server, ready for the AI key |
| `record`, `think` | Listen and release to send, then wait for the response |
| `preview`, `review`, `reading` | Live view, frozen photo with upload and retake controls, model analysis |
| `speak` | Answer and stop hint. If no answer is supplied, show the waveform |
| `reply` | Answer and next-question hint |
| `more` | Answer, with a continuation button on the final screen |
| `approve` | Review a complete action and choose to deny or allow it once |
| `setup`, `error` | Supplied explanation, otherwise a generic status and action hint |

`app_hello_status` accepts a live handle, a state from the table and optional
NUL-terminated UTF-8. It copies up to 1024 bytes before returning. The caller
may reuse its memory immediately. Keep each answer segment within that limit.
Paragraphs and long lines flow across seven-row pages. A partial UTF-8 scalar
is dropped at the end. The upper-right lock button remains available during
network requests, speech and action review.
Never pass credentials, account data or raw network diagnostics.

The UI starts covered. Before displaying the keypad, a worker can register
`app_hello_set_pin_feedback` with an optional, nonblocking function. GSP calls
it once after releasing the mailbox for each accepted digit (including the
sixth) or effective erase or clear. It receives no key or result information.
The function must remain valid until GSP dispatch stops. Setting it to NULL
disables future callbacks but does not join one already in flight.

The worker owns PIN verification, storage, retry
throttling and the 15-minute idle deadline. Publish the appropriate PIN state
once on entry. The keypad shows only the number of digits. The first entry in
`pin_set` is kept in RAM until repeated or cancelled. An idle minute clears
unfinished entries, including the original value being repeated. A matching pair or a
complete unlock entry switches to busy. Poll `app_hello_take_pin` from one
worker with a seven-byte buffer. On success, verify the six ASCII digits and
wipe all seven bytes promptly. Each submission can be consumed only once.
Call `app_hello_unlock` only on success, then publish a fresh ordinary view.
While covered, ordinary updates are ignored. A manual lock obscures the
current view, clears queued content and actions, and sets a one-shot request.
Poll `app_hello_take_lock` throughout any ongoing operation, cancel the operation
and reset the worker's own session. Automatic locking uses the same PIN states.

Publish `approve` once per action, with complete text including all parameters.
Bind the one-shot decision from `app_hello_take_approval` to that action and
enforce the server deadline in the worker. A new status invalidates stale
decisions. A user can deny from any page. Advancing waits 400 ms
per review page. Allowing requires reaching the last page, waiting 800 ms
and a successful render. Oversized, blank, malformed, unsupported or
non-printable input (except LF) disables approval. Never pre-truncate or
normalize approval text. For `more`, consume `app_hello_take_more` once before
requesting the next segment. The controller never contacts a server.

Publish from normal worker tasks only. Publishers may wait briefly for a
mailbox copy, without a fixed timeout. The GSP thread never waits for this
mutex. The timer requests a 20 ms interval. Frame selection, PIN clearing
and review deadlines use monotonic elapsed time even if display updates lag.
Intermediate states can coalesce. Invalid states and null handles are ignored.
Only the GSP thread calls scene setters. Its most recent error is available
from `app_hello_read`, whose historical `count` and `celebrating` fields
now indicate render updates and active animation. Read diagnostics only on
that thread or when dispatch is quiescent.

The controller borrows `ui`, which must outlive it. Creation clears a valid
output slot on error and reports invalid arguments or allocation failure.
If installing callbacks and rolling back the timer both fail, the output
retains the controller so the owner can retry cleanup after dispatch stops.
Retain the controller through device reboot. To release it on Host, stop
all publishers and quiesce GSP dispatch before `app_hello_destroy`. Timer
deletion alone does not join an in-flight callback. A null owned handle
is safe to release repeatedly. A cleanup failure keeps the handle for retry.

## Preview and fonts

From the staged local framework workspace with the project's pinned ESP-GSP 1.5.1 installed, run

```sh
HERMES_SIM_STATE=demo python mosaico.py project sim --project projects/jesnieco --headless --duration 11
HERMES_SIM_STATE=pin_set HERMES_SIM_AFTER=approve python mosaico.py project sim --project projects/jesnieco --interactive
HERMES_SIM_STATE=pin HERMES_SIM_REJECT_FIRST=1 HERMES_SIM_AFTER=more python mosaico.py project sim --project projects/jesnieco --interactive
HERMES_SIM_STATE=reply HERMES_SIM_TEXT='你好。' python mosaico.py project sim --project projects/jesnieco --interactive
```

Use synthetic digits only. The Host adapter defaults to the locked keypad,
accepts every state above, and simulates success after a complete entry.
It neither stores a verifier nor performs real authentication. Demo drives
the same worker API on a timer, including error recovery. It does not test
the board's physical AI key, speaker, microphone, network or real responses.

The reply font uses the 7,110-character corpus in `ui/fonts/reply.txt`,
including all 6,763 GB2312 Han characters, ASCII and additional punctuation
and characters. Unsupported characters such as emoji can appear as question
marks. The compiler embeds selected glyphs only. Keep `ui_apps` at the
project's 5 MiB budget and repackage both the application and its matching
UI bundle after scene or glyph changes. Regenerate the scene and approval
glyph bitmap together from the top-level `checks/ui` directory with
`PROJECT=/path/to/app_hello python3 layout.py`.

The upstream [Noto Sans CJK SC Regular](https://github.com/notofonts/noto-cjk/blob/main/Sans/OTF/SimplifiedChinese/NotoSansCJKsc-Regular.otf)
font is unmodified and distributed with [SIL OFL 1.1](ui/fonts/OFL-NotoSansCJKsc.txt).
The PIN headings and numerals use [DejaVu Sans Bold](ui/fonts/LICENSE).
