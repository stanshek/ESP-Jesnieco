# app_link

Device-only station manager and HTTPS transport for Jesnieco on ESP32-S31. This
component owns the Wi-Fi driver, default station and SNTP for the lifetime of
the application. It uses the existing public app_config Wi-Fi loader, ESP-IDF
network, event, timer, log, NVS and FreeRTOS APIs, and the mbedTLS CA bundle.
It does not provision the device or modify Vibe Mode data.

## Lifecycle

Call after nvs_flash_init() and Recovery startup. No other component should
create a station or start SNTP. The shared TCP/IP stack and event loop stay
alive for ESP-Iris. The UI should remain usable even when initialization fails.

```c
esp_err_t err = app_link_init();
/* In a worker after a lease is available */
if (err == ESP_OK && app_link_online()) {
    err = app_link_check();
}
```

- Call init once in the main task. It reads Wi-Fi from Vibe Mode, clears
  transient buffers, configures RAM-only Wi-Fi and starts a 4096-byte station
  task. Vibe Mode may specify an open network with an explicit empty password.
  Protected networks require WPA2 or newer. Missing shared keys report
  ESP_ERR_NVS_NOT_FOUND. Other errors propagate from app_config or ESP-IDF.
  Correct settings in Vibe Mode before re-launching the application.
- Once init returns successfully, any ordinary task can poll app_link_online().
  It reflects IPv4 lease state. Reconnection backs off from 1 to 30 seconds,
  with a 30-second wait per association and DHCP attempt.
- Serialize all PIN, lock, check, voice, brief, image and action requests on one voice
  worker with a 16 KiB stack. Avoid blocking UI, driver or event callbacks.
  Pairing changes must use the same serialization and invalidate the session.
  Each request reads the single pair blob from the jesniecov1 namespace. It
  contains two NUL-terminated ASCII strings, a 64-hex device credential and
  a .ts.net name. Keep credentials, requests and responses out of diagnostics.
- The transport owns one volatile, server-issued session token bound to its
  paired host. A reboot starts locked. The coordinator handles inactivity,
  and the server independently enforces session expiry. Use app_link_lock()
  to discard the token locally and request server revocation. The local lock
  also takes effect when offline or if the server cannot be reached.
  `app_link_forget()` clears the local session and staged turn ticket without
  contacting the server.
- The assistant owns any recoverable turn ticket in RAM. On the same
  serialized worker, call `app_link_set_turn(ticket)` before a ticketed
  ask, pause or resume, then `app_link_set_turn(NULL)` immediately after it
  returns. The setter copies exactly 32 lowercase hexadecimal characters
  from a NUL-terminated string. NULL or malformed input clears the copy.
  No ticket is persisted, logged or included in health diagnostics. A ticket
  on its own cannot authenticate, unlock, approve or deny anything.
- The session owner calls `app_link_usage_start(ticket, callback)` or
  `app_link_center_start(ticket, ack_id, callback)` with a nonzero ticket,
  serialized with credential changes. `app_link_team_start(ticket, callback)`
  is a read-only wrapper for the latter with a zero ID. The coordinator
  controls outstanding requests.
  The owner reads NVS on its internal stack, copies the session header and
  destination, and sends a single job pointer to a dedicated worker. The first
  job creates this task with a 16 KiB PSRAM stack. All panels reuse the task
  for the rest of the boot. Frame and snapshot storage is allocated in PSRAM
  per job, wiped after the callback and freed. Each job owns a separate HTTPS client and cannot
  change credentials. After a successful start the callback runs once with the
  original ticket and a borrowed snapshot, or a null pointer and error.
  Copy any data needed after the callback. A start failure returns directly.
  A lock can race with a queued or active read. Invalidate tickets on lock
  and reauthentication. Ignore callbacks from expired tickets, including
  authorization failures, to protect a newer session.
- Token Monitor and AI collaboration each use a 1024-byte HTTP receive
  buffer. Other requests retain 4096 bytes. The TLS input limit remains
  16384 bytes. With the extra worker stack, mbedTLS on internal RAM alone
  could fail during setup with `-0x008D` on the pinned IDF. The default IDF
  allocator prefers PSRAM above 16384 bytes, including a full incoming TLS
  record with framing overhead. Certificate and time checks stay enabled.
- The time gate waits up to 15 seconds for a successful SNTP update this boot.
  The default servers are ntp.aliyun.com and pool.ntp.org. DNS, NTP and
  outbound HTTPS must work. The host certificate must chain to a bundled root,
  validate for the host name and remain unexpired. There is no HTTP fallback.
- Keep ESP_WIFI_ENABLED, ESP_HTTP_CLIENT_ENABLE_HTTPS, MBEDTLS_HAVE_TIME,
  MBEDTLS_HAVE_TIME_DATE, MBEDTLS_CERTIFICATE_BUNDLE and the full root set
  enabled. Use LWIP_SNTP_MAX_SERVERS=2 for both sources, and leave dynamic
  log control enabled. Do not raise Wi-Fi or HTTP log levels during operation.
  The default template retains crash dumps, which may contain private data.

## Wire format and buffers

All requests use HTTPS POST with Bearer authentication. Redirects, automatic
replay and credential retries are disabled. Request budgets are 120 s for
/voice, /vision, /analyze, /brief and /action, and 20 s for other operations
including /usage and /center, plus the clock gate. Connect and individual
body I/O waits are limited to 12 s. The worker checks elapsed time between
operations, so a blocking SDK call can extend the budget. Requests use
application/octet-stream except /voice, /vision and /analyze.

- /check uses the device credential with an empty body. On HTTP 200,
  app_link_pin_status() maps exactly `new` to setup required and `ok` to
  existing PIN. app_link_check() accepts either healthy status.
- /enroll (first setup) and /unlock use the device credential. The caller
  passes a NUL-terminated PIN string and must clear its own buffer after the
  call. Only the six ASCII digits go in the request body. A successful
  HTTP 200 must contain exactly 64 lowercase hexadecimal session characters.
  An unsuccessful unlock leaves the device locked.
- /lock uses the outgoing session credential with an empty body and expects
  exactly `ok`. A missing session is already locked and needs no request.
- /pause posts an empty body with the outgoing session and
  `X-Jesnieco-Turn`. It expects exactly `ok`. The worker clears its session
  and ticket before network I/O, even when setup fails. A failed request
  does not confirm that the server kept the turn or revoked the session.
- /usage and /center read snapshots using an empty POST body and a live session
  without renewing it. To clear one new-completion reminder, /center accepts
  its opaque nonzero uint64 ID as eight little-endian bytes. This receipt
  affects Jesnieco only. It cannot mark a conversation read in the source
  app, authorize a task or resume a turn. No turn header is sent.
  A 200 must contain one [TOK2 or AIC3 frame](../app_usage/README.md),
  respectively. A 202 means pending, 404 means the bridge lacks the endpoint
  and 503 means no current data. Each header or body read can resume twice
  on HTTP EAGAIN on the same connection, subject to the remaining budget.
  No retry sends another POST.
- /brief posts an empty body with a live session without renewing it.
  It accepts one /voice frame containing an `R` prefix, nonempty UTF-8 text
  and optional ADPCM audio. The prefix counts toward the 1024-byte limit.
  Continuations, approval and polling frames fail validation.
- /action uses the active session for `allow`, `deny`, `poll`, `next`
  (continue a multipart reply), and `resume`. Only `resume` carries
  `X-Jesnieco-Turn`. After a fresh PIN unlock, stage the original ticket
  and send the six ASCII bytes `resume` once. The client never resends the
  original audio. It accepts only a W, A, R, M or Q reply prefix. Approval
  requests still require the user's decision. Missing or expired turns
  leave the new session valid.
- /voice includes `X-Jesnieco-Turn` only when the caller supplies a valid
  ticket. It still works without one for older callers. The session is
  required. The route accepts 4,000 to 240,000 mono 16 kHz
  signed 16-bit samples. It sends audio/x-ima-adpcm (two samples per byte,
  high nibble first, predictor and index reset to zero, odd lengths padded
  by a zero sample). On HTTP 200 both /voice and /action return a
  little-endian 32-bit UTF-8 byte count, that many UTF-8
  text bytes and optional audio in the same encoding. A text-only reply succeeds with
  zero samples. A reply containing neither audio nor text fails validation.
- Only after manual confirmation, use `app_link_analyze` for image analysis
  (/analyze) or `app_link_vision` for OCR (/vision). Each call sends one
  `image/jpeg` with the active PIN session. Never retry on the other route.
  A missing /analyze returns APP_LINK_ERR_LEGACY so that an older bridge
  cannot substitute OCR text for model output. The client
  checks SOI and EOI markers and caps the payload at 256 KiB. It borrows
  the image directly until return. The caller owns erasing and releasing it.
  The response uses the /voice frame with a mandatory `R` (final) or `M`
  (more) prefix followed by nonempty UTF-8 text. The prefix counts toward
  the 1024-byte limit. Approval and polling frames are rejected. The caller
  must enforce the same restriction on subsequent /action next replies
  belonging to the image.
- Pass a nonblocking cancellation predicate to both image APIs. It runs
  synchronously on the voice worker before transfer, before opening the
  connection, between I/O calls (including before each write of up to 4096
  bytes), and before successful return. If true, further writes stop and
  no reply is published. It cannot interrupt a blocking SDK call or retract
  sent bytes. Do not reenter app_link in the predicate. On lock the worker
  must still revoke the session after return. Never retry the same photo.
- Callers retain all buffers throughout the call. Pass writable text storage of
  1025 bytes for a 1024-byte reply plus NUL, and up to 400000 output samples
  for 25 s of audio. Smaller buffers reject oversized replies. The client reads
  into a reusable 200,000 byte PSRAM buffer in bounded pieces, including chunked bodies.
  On failure text is empty and the advertised output length is zero. Ignore
  partial buffer contents and clear caller-owned sensitive data after use.

## Result codes

The serialized voice worker can call `app_link_last_turn()` immediately
after a voice, brief, photo or action call. It reports the last step reached and
the numeric HTTP status, or zero if no valid status was read. The worker
resets it before local validation. Concurrent dashboard polls do not touch it.
An error while waiting for headers does not tell whether the photo arrived.
Do not replay a request to obtain a status code.

| Result | Meaning |
|---|---|
| APP_LINK_ERR_UNCONFIGURED | Missing or malformed app-owned host or token |
| APP_LINK_ERR_UNAUTHORIZED | Missing session, changed host, HTTP 401 or 403. Foreground requests clear the session |
| APP_LINK_ERR_PIN_STATE | HTTP 409 outside pause and resume. Foreground requests clear the session. Recheck setup state |
| APP_LINK_ERR_NO_TURN | Pause or resume lacks a valid ticket, or returns HTTP 409. A missing ticket sends no request |
| APP_LINK_ERR_SILENT | HTTP 422, no speech detected |
| APP_LINK_ERR_RATE_LIMIT | HTTP 429 |
| APP_LINK_ERR_SERVER | Other non-200 status, including a redirect |
| APP_LINK_ERR_PENDING / NO_SYNC | Usage or team snapshot pending or unavailable |
| APP_LINK_ERR_LEGACY | HTTP 404 on a ticketed request, /usage, /center, /brief, /vision or /analyze. Older services also return HTTP 400 for the unknown resume verb. HTTP 503 on /brief or either image route maps to APP_LINK_ERR_SERVER |
| APP_LINK_ERR_OFFLINE | Station lacks an IP address |
| APP_LINK_ERR_CLOCK | Time was not synchronized before the wait expired |
| APP_LINK_ERR_TRANSPORT | DNS, TLS, socket or incomplete transfer failure |
| ESP_ERR_TIMEOUT | Request budget or network read timeout |
| ESP_ERR_INVALID_SIZE | Excess input, text, audio or check bytes |
| ESP_ERR_INVALID_RESPONSE | Invalid UTF-8, frame, alignment or probe payload |
| ESP_ERR_INVALID_STATE | Image upload or reply cancelled, duplicate init, conflicting owner or unsafe log level |

Other NVS, memory and ESP-IDF failures propagate. Correct a pairing problem
through the app's pairing flow, keeping existing Wi-Fi and Recovery intact.
