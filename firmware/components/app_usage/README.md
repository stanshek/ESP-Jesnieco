# Device dashboard snapshots

The HTTPS client and UI share these portable C value types. Call
`app_usage_decode(bytes, length, &snapshot)` for /usage or
`app_team_decode(bytes, length, &snapshot)` for /center. Pass one complete frame
and distinct caller-owned buffers. The decoders never block or retain data.
Invalid frames return false and clear the output.

## Token Monitor iCloud counters

TOK2 is 126 bytes, little endian. The four ASCII magic bytes are followed by
one byte each of flags (bit 0 partial, bit 1 stale, bit 2 missing tool data),
weekday (Mon=0), hour and minute of the newest valid Shanghai snapshot.
Seven uint64 day totals end today. Three uint64 tool counts sum to today's
total. Three NUL-padded 12-byte ASCII names follow (letters, digits and hyphen).
An empty row has zero tokens. Extra or unknown tools share the Other row.
The final two bytes count valid today windows and known nonretired devices.
Zero valid devices is an error. A single device or missing windows mark the
result partial. Device names and IDs never enter the wire format.

## Work center and subscription quotas

AIC3 is 2,412 bytes, little endian. Its 12-byte header consists of the
four-byte magic, Shanghai hour and minute, number of populated tasks and
number of populated quotas (one byte each), followed by a uint32 event digest.
Unused slots are all zero. Text is UTF-8, padded on the right with NUL bytes.
The decoder supplies an extra NUL in memory even for a full slot. Keep the
snapshot off the task stack. Clear it on lock and never log titles or IDs.

| Offset | Slots | Bytes each | Contents |
| --- | ---: | ---: | --- |
| 12 | 8 | 28 | Codex, Grok Bot, Hermes, T3 Code, Gemini, Muse, DeepSeek, Antigravity |
| 236 | 24 | 76 | Task details. Counts may exceed this preview. |
| 2060 | 8 | 44 | Quota windows, possibly several per provider |

### Agent row

- Bytes 0–1 are state (0 unavailable, 1 idle, 2 running, 3 waiting,
  4 failed, 5 completed) and kind (0 none, 1 chat, 2 automation, 3 job,
  4 board, 5 code). Bytes 2–11 are five uint16 fields for running, waiting,
  failed, natively unread completions and age in minutes.
- Bytes 12–14 are specific to T3 Code. They give the configured remote
  count, online remote count and local readiness flag. A local or online
  remote source is necessary and sufficient for T3 availability.
- Byte 15 contains flags. Bit 0 marks a detected agent. Bit 1 marks an open
  app and requires bit 2, which indicates a known process state. An absent
  agent has a zero row. A detected agent may still have unavailable tasks.
- Bytes 16–19 hold an optional uint32 digest of pending tasks, zero when
  none are waiting. Bytes 20–27 contain four uint16 fields for approvals
  (included in waiting), interruptions (included in failed), new completions
  without native receipts (separate from unread) and a reserved zero.
- Each count is bounded at 999. Idle or unavailable agents have zero kind,
  counts and age. Other states require a positive matching count. Completed
  includes natively unread or separately tracked new completions.

### Task detail

Each task has a unique nonzero uint64 event ID, a zero-based source byte, a
type byte, uint16 age in minutes and a 64-byte title. Types 1 through 7 mean
approval, other pending input, interruption, other failure, natively unread
completion, new completion and running. Per-type details cannot exceed the
corresponding row count. An ID carries no authorization.

### Quota window

Four single bytes hold provider (1 Codex, 2 Gemini, 3 Grok, 4 DeepSeek),
remaining percentage, threshold in remaining percentage and flags (bit 0
stale). Each percentage is 0–100, or 255 for unknown. A uint32 gives minutes
until reset, or UINT32_MAX for unknown. The last two fields are a 16-byte
window label and 20-byte amount. An unknown percentage must not be displayed
as zero or used to trigger a warning.
