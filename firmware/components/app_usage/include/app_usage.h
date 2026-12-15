// SPDX-License-Identifier: Apache-2.0
#pragma once
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

enum {
    APP_USAGE_DAYS = 7, APP_USAGE_ROWS = 3, APP_USAGE_NAME = 12, APP_USAGE_BYTES = 126,
    APP_USAGE_PARTIAL = 1, APP_USAGE_STALE = 2, APP_USAGE_TOOL_GAP = 4,
};

typedef struct {
    uint64_t days[APP_USAGE_DAYS];  /* Oldest first, including today. */
    uint64_t counts[APP_USAGE_ROWS]; /* Today only. Other includes remaining clients. */
    char names[APP_USAGE_ROWS][APP_USAGE_NAME + 1];
    uint8_t flags, weekday, hour, minute; /* Shanghai time, Monday = 0. */
    uint8_t active, expected; /* Valid today windows and known nonretired devices. */
} app_usage_t;

/** Decode exactly one TOK2 snapshot, clearing out on malformed input. */
bool app_usage_decode(const uint8_t *wire, size_t size, app_usage_t *out);

enum {
    APP_TEAM_ROWS = 8, APP_TEAM_ITEMS = 24, APP_QUOTA_ROWS = 8, APP_TEAM_BYTES = 2412,
    APP_TEAM_TITLE = 64, APP_QUOTA_LABEL = 16, APP_QUOTA_AMOUNT = 20,
};
enum { APP_TEAM_PRESENT = 1, APP_TEAM_OPEN = 2, APP_TEAM_PROCESS = 4 };
enum {
    APP_ITEM_APPROVAL = 1, APP_ITEM_WAITING, APP_ITEM_INTERRUPTED, APP_ITEM_FAILED,
    APP_ITEM_UNREAD, APP_ITEM_FRESH, APP_ITEM_RUNNING,
};
enum { APP_QUOTA_CODEX = 1, APP_QUOTA_GEMINI, APP_QUOTA_GROK, APP_QUOTA_DEEPSEEK };
enum { APP_QUOTA_STALE = 1, APP_QUOTA_UNKNOWN = 255 };
enum {
    APP_TEAM_UNAVAILABLE, APP_TEAM_IDLE, APP_TEAM_RUNNING, APP_TEAM_WAITING,
    APP_TEAM_FAILED, APP_TEAM_DONE,
};
enum {
    APP_TEAM_KIND_NONE, APP_TEAM_KIND_CHAT, APP_TEAM_KIND_AUTOMATION,
    APP_TEAM_KIND_JOB, APP_TEAM_KIND_BOARD, APP_TEAM_KIND_CODE,
};

typedef struct {
    uint8_t state, kind;
    uint16_t running, waiting, failed, done, age; /* done = natively unread; age in minutes. */
    uint8_t remote_total, remote_online, local_ready; /* T3 Code only. */
    uint8_t flags;
    uint32_t waiting_event; /* Optional digest of tasks awaiting attention. */
    uint16_t approval, interrupted, fresh; /* Subsets of waiting, failed; fresh is separate. */
} app_team_row_t;

typedef struct {
    uint64_t id; /* Opaque event identity, never a credential. */
    uint8_t source, type; /* Zero-based row and APP_ITEM_* category. */
    uint16_t age; /* Minutes. */
    char title[APP_TEAM_TITLE + 1];
} app_team_item_t;

typedef struct {
    uint8_t provider, remaining, threshold, flags; /* Percentages 0..100 or APP_QUOTA_UNKNOWN. */
    uint32_t reset_minutes; /* UINT32_MAX if unknown. */
    char label[APP_QUOTA_LABEL + 1], amount[APP_QUOTA_AMOUNT + 1];
} app_quota_row_t;

typedef struct {
    uint8_t hour, minute, item_count, quota_count;
    uint32_t event; /* Deduplication digest. Zero means no events. */
    app_team_row_t rows[APP_TEAM_ROWS]; /* Only rows with APP_TEAM_PRESENT are visible. */
    app_team_item_t items[APP_TEAM_ITEMS];
    app_quota_row_t quotas[APP_QUOTA_ROWS];
} app_team_t;

/** Decode one AIC3 snapshot into caller-owned storage, clearing out on malformed input. */
bool app_team_decode(const uint8_t *wire, size_t size, app_team_t *out);

#ifdef __cplusplus
}
#endif
