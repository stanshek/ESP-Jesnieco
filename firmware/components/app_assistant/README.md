# Jesnieco voice coordinator

Call app_assistant_start after Iris, NVS and the device UI are ready. One lifetime worker owns the active-low AI key, microphone, speaker, UI status and 16 kHz mono buffers. Recording stops at key release or 15 s. A second press interrupts playback. A 45 s timer hides the previous reply. Failures do not resend voice.

The USB-only Iris service `0x4e59` exposes three methods. Method 1 enrolls
the device with 64 lowercase ASCII hex characters followed immediately by
the bridge's `.ts.net` DNS name. Method 2 reads health counters. Method 3
sends the bundled one-second test signal (440 Hz followed by 660 Hz) through
the normal voice transport. Speech recognition may return no text for these
tones. To verify recognition, hold the AI key and speak after unlocking.

The service cannot activate the microphone or read the device key. Revoke
the credential on the bridge before transferring the device. The application
does not enable flash encryption.

At startup the worker waits for Wi-Fi and the authenticated PIN status before
showing the keypad. The user enters a private six-digit PIN twice on first
use and once after lock. The AI button and test RPC are unavailable on the
lock screen. Manual lock masks the UI immediately. The worker drops its RAM
session and requests revocation on Bridge. Both sides use a 900-second
inactivity limit. Polling and speech playback do not extend the limit. While
a network request is in flight, remote cancellation may arrive later.

The worker initializes the optional BSP motor and a device-lifetime ESP
one-shot timer before opening the keypad. Each accepted PIN edit requests
the same 32% PWM pulse for 24 ms. A pulse in progress absorbs overlapping
requests without delaying input or queuing later vibrations. The GSP and
timer tasks serialize motor writes with an atomic flag. A failed timer start
stops the motor immediately. A failed stop is retried once and disables
further pulses until reboot. PIN verification is independent of feedback.

Only allow/deny actions on the active native approval screen answer an
approval. W means poll without resubmitting, A means review, Q means clarify
by voice, M means more text is available, R means a final text segment.
The worker discards old reply buffers and pending input when locking.

## Interrupted voice answers

Each new voice request gets a fresh 128-bit ticket from ESP-IDF's
`esp_fill_random`. Only the voice worker keeps its 32 lowercase hex digits
in RAM. It supplies the ticket to app_link for the original ask, pause and
resume calls under the session mutex. No ticket appears in USB health,
NVS, dashboard requests, photos, approvals or audio playback.

During an unfinished voice request, an idle lock, failed poll or network
loss keeps the ticket. After clearing the screen, audio and local reply,
the worker requests a best-effort pause while online. Offline it forgets
the login immediately. A manual lock, new pairing, PIN enrollment, approval
screen, photo or new voice request discards any previous ticket.
Normal delivery also discards it. A reboot loses it.

After successful PIN verification the worker sends one resume request.
A waiting reply continues ordinary polling. A recovered answer appears
as text first. If audio is available, tap **继续** on the last screen of
the segment to hear it locally. For an M response a second tap after
playback requests the next segment. The first tap, recovery, playback
and polling leave the PIN deadline unchanged. Locking again wipes any
unplayed audio. A missing ticket or older service shows a brief message
then returns to ready. Recovery never resubmits audio or an approval.

Run `bash checks/photo_flow/run.sh` to exercise the coordinator with a
simulated clock, PIN flow, link, speaker and camera under ASan and UBSan.

Ready, reply and more poll for a dashboard ticket while the AI key is up.
An expired reply returns the hidden Jesnieco page to ready without interrupting
the dashboard. Speech and approval keep their normal priority.
The voice worker starts at most one asynchronous read via app_link. A
completion publishes only to the original app_hello ticket and atomically
releases the busy flag. No audio buffer or idle deadline is touched.
Holding the AI key while viewing the dashboard follows the normal recording
path. The next foreground state preempts the dashboard.

In the ready state, USB health method 2 reports `usage_ok` and `team_ok`.
These boot counters count successful decodes of TOK2 and AIC3, including
responses that arrive after leaving a page. They do not indicate rendering,
source freshness, or the number of tasks. No dashboard values are exposed.
For each page, `usage_err` / `team_err` and `usage_ms` / `team_ms` describe
the most recent completion. A zero status before the first completion
does not imply success. `poll_start_fail` counts immediate submission errors
since boot. `poll_block` samples the largest free internal 8-bit block in
bytes just before the latest submission. Outside ready all these fields
are omitted.

## Collaboration

The ready view shares one background request slot between Token Monitor
and the two AIC3 panels, with usage requests first. A team ticket is due one
second after unlock, then every 30 s on the home view or 15 s in the panel.
A first partial T3 response gets a single earlier follow-up after 7.5 s.
The center request optionally carries one local reminder ID. It has no
authority to speak, approve a request or alter a source read receipt.
Lock, expiry, the camera and active native dialogue controls take priority.

## Photo preview and analysis

The unlocked worker accepts OPEN only in ready. While the camera owns the
foreground, the worker polls for UI actions every 20 ms between driver calls.
Neither the AI key, the diagnostic clip nor a sensor is a shutter or upload
control. Preview and review each expire after 45 seconds. Neither preview,
shutter nor retake extends the PIN deadline.

The worker allows one preview interval for the waiting view to render
before opening the camera, polling for cancellation every 20 ms.
On a transient initialization, open or stream-start error the worker may
reopen once after 500 ms. This includes a warm-up timeout. The previous
camera must have been fully released. A missing module, failed cleanup,
cancellation or lock prevents this retry. After a stream restart during
preview, the worker discards any pending shutter and re-arms the guard on
the new image. Persistent errors show the stage and numeric error for
eight seconds. A stream startup timeout suggests a full power cycle.
After a photo or continuation failure, USB health fields `err`, `cam` and
`http` report the local error, failed stage and HTTP status. A status of
zero means no usable response status was recorded. HTTP 200 can still
accompany a failed read or invalid reply. A disconnect does not preempt
the brief error page. Lock takes precedence. Read these fields before
the next foreground action or unlock attempt clears them. No image,
credentials or model text are part of these diagnostics.

The preview target interval is 140 ms. The worker borrows its idle audio
input buffer for one 240 × 320 RGB565 frame, publishes it by copy, and wipes
the scratch space before review or exit. SHUTTER encodes the last published
frame as a full-resolution JPEG and closes the stream before review. No
second capture is taken. A shutter within 300 ms of the first frame or an
upload within 300 ms of entering review is rejected. RETAKE erases the JPEG
before opening the camera again.

Only UPLOAD in review submits the retained JPEG to /analyze. The worker
rechecks the session and cancellation after obtaining the transport mutex.
It releases the JPEG before playback, including on failure or cancellation.
Locking can stop future sends but cannot retract bytes already sent. There
is no network retry, automatic upload, or fallback to the older OCR endpoint.

Analysis and its next actions accept only nonempty R or M text. A new
voice request restores native conversation semantics. An expired session
locks the screen.
