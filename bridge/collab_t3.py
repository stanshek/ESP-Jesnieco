"""T3 Code v2 projection metadata only. Standalone, Python 3.9+, no T3 process needed."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
import stat
import time


SHANGHAI = timezone(timedelta(hours=8))
RUN_AGE = 15 * 60
WAIT_AGE = 24 * 3600
LIMIT = 128
# t3_thread_list returns the run enum plus idle. Preparing, queued and
# starting do not by themselves establish an active run.
THREAD_STATES = ('idle', 'preparing', 'queued', 'starting', 'running', 'waiting',
                 'completed', 'interrupted', 'failed', 'cancelled', 'rolled_back')

# Select the newest run before checking its status. A cancelled retry suppresses
# the preceding outcome. Child threads and individual tool calls are not jobs.
LATEST = """
    SELECT t.thread_id, r.run_id, r.status, r.requested_at, r.completed_at
    FROM orchestration_v2_projection_threads t
    JOIN projection_projects p ON p.project_id=t.project_id
    JOIN orchestration_v2_projection_runs r ON r.thread_id=t.thread_id
      AND r.ordinal=(SELECT max(ordinal) FROM orchestration_v2_projection_runs
                      WHERE thread_id=t.thread_id)
    WHERE t.archived_at IS NULL AND t.deleted_at IS NULL
      AND p.archived_at IS NULL AND p.deleted_at IS NULL
      AND NOT EXISTS (SELECT 1 FROM orchestration_v2_projection_subagents s
                      WHERE s.child_thread_id=t.thread_id)
    ORDER BY (r.status IN ('waiting','running')) DESC, t.updated_at DESC LIMIT ?
"""
PENDING = """
    SELECT q.created_at, q.kind FROM orchestration_v2_projection_runtime_requests q
    JOIN orchestration_v2_projection_nodes n ON n.thread_id=q.thread_id AND n.node_id=q.node_id
    WHERE q.thread_id=? AND n.run_id=? AND q.status='pending' AND q.resolved_at IS NULL
      AND q.kind IN ('command','file-read','file-change','mcp-elicitation','permission','user_input')
    ORDER BY q.created_at DESC LIMIT 1
"""
LAST_ITEM = """
    SELECT updated_at FROM orchestration_v2_projection_turn_items
    WHERE thread_id=? AND run_id=? ORDER BY ordinal DESC LIMIT 1
"""


def present(home: Path) -> bool:
    root = home / '.t3'
    path = root / 'userdata' / 'statev2.sqlite'
    return path.is_file() and not any(p.is_symlink() for p in (home, root, path.parent, path))


def _uri(home):
    root = home / '.t3'
    path = root / 'userdata' / 'statev2.sqlite'
    if any(p.is_symlink() for p in (home, root, path.parent)) or not stat.S_ISREG(path.lstat().st_mode):
        raise OSError('Unsafe T3 database')
    # Read a live WAL without ignoring committed turns or creating sidecars.
    present = set()
    for suffix in ('-wal', '-shm', '-journal'):
        try:
            mode = path.with_name(path.name + suffix).lstat().st_mode
        except FileNotFoundError:
            continue
        if not stat.S_ISREG(mode):
            raise OSError('Unsafe T3 sidecar')
        present.add(suffix)
    if present and present != {'-wal', '-shm'}:
        raise OSError('T3 database busy')
    return path.absolute().as_uri() + ('?mode=ro' if present else '?mode=ro&immutable=1')


def _instant(value):
    if not isinstance(value, str) or len(value) > 40:
        return None
    try:
        stamp = datetime.fromisoformat(value.removesuffix('Z') + ('+00:00' if value.endswith('Z') else ''))
        return stamp.timestamp() if stamp.tzinfo else None
    except (ValueError, OverflowError, OSError):
        return None


def _seconds(value):
    stamp = _instant(value)
    return int(stamp) if stamp is not None else None


def _key(peer, thread, run):
    # A second request in a new run must be visible. Changes to the thread's
    # updatedAt, title and other UI state must not produce a new notification.
    return hashlib.sha256(json.dumps(['t3', peer, thread, run], ensure_ascii=True).encode()).hexdigest()


def _metadata(db, thread, now, completed):
    # Fetch only the app's visit fields. A default T3 thread title may contain
    # the initial prompt, so only a user-renamed title can leave SQLite.
    from collab_local import safe_title
    settled, snoozed, visit, title = db.execute("""
        SELECT json_extract(payload_json, '$.settledOverride'),
               json_extract(payload_json, '$.snoozedUntil'),
               json_extract(payload_json, '$.lastVisitedAt'),
               CASE WHEN json_type(payload_json, '$.titleRenamed')='true'
                     AND length(title) BETWEEN 1 AND 40 THEN title END
        FROM orchestration_v2_projection_threads WHERE thread_id=?
    """, (thread,)).fetchone()
    if settled == 'settled' or (_seconds(snoozed) or 0) > now:
        return None
    seen, end = _instant(visit), _instant(completed)
    # T3 can mark a thread unread by setting its visit time to 1 ms before
    # completion. Do not compare two epoch seconds rounded to integers.
    unread = seen < end if seen and end and 0 < seen < now+1 else None
    return safe_title(title), unread


def _rows(db, now, *, center=False):
    today = int(datetime.fromtimestamp(now, SHANGHAI).replace(
        hour=0, minute=0, second=0, microsecond=0).timestamp())
    result = []
    metadata = center and 'payload_json' in {r[1] for r in db.execute(
        'PRAGMA table_info(orchestration_v2_projection_threads)')}
    for thread, run, status, requested, completed in db.execute(LATEST, (LIMIT,)):
        start = _seconds(requested)
        if (not isinstance(thread, str) or not 0 < len(thread) <= 256 or not start or not 0 < start <= now
                or (center and not _identifier(run))):
            continue
        details = _metadata(db, thread, now, completed) if metadata else ('', None)
        if details is None:
            continue
        title, unread = details
        pending = None
        if status in ('completed', 'failed') or (center and status == 'interrupted'):
            stamp = _seconds(completed)
            if not stamp or not start <= stamp <= now or (stamp < today and unread is not True):
                continue
            state = 'done' if status == 'completed' else status
        elif status in ('running', 'waiting') and completed is None:
            pending = db.execute(PENDING, (thread, run)).fetchone()
            if pending:
                stamp = _seconds(pending[0])
                if not stamp or not max(start, now-WAIT_AGE) <= stamp <= now:
                    continue
                state = 'waiting'
                if center and pending[1] in ('command', 'file-read', 'file-change', 'permission'):
                    state = 'approval'
            elif status == 'running':
                item = db.execute(LAST_ITEM, (thread, run)).fetchone()
                stamp = _seconds(item[0]) if item else start
                if not stamp or not max(start, now-RUN_AGE) <= stamp <= now:
                    continue
                state = 'running'
            else:
                continue  # A provider wait alone need not require the user.
        else:
            continue
        # A new permission may arrive on the same run after a previous decision.
        key = _key(None, thread, [run, pending] if center and pending else run)
        row = (key, state, stamp, 'code')
        result.append(row + (title, unread) if center else row)
    return sorted(result, key=lambda row: (-row[2], row[0]))


def _collect(home, now, *, center):
    try:
        with closing(sqlite3.connect(_uri(home), uri=True, timeout=0.05)) as db:
            db.execute('PRAGMA query_only=ON')
            db.execute('PRAGMA trusted_schema=OFF')
            db.execute('PRAGMA temp_store=MEMORY')
            deadline = time.monotonic() + 0.25
            db.set_progress_handler(lambda: time.monotonic() >= deadline, 1000)
            db.execute('BEGIN')
            return _rows(db, now, center=center)
    except (OSError, sqlite3.Error):
        raise OSError('T3 metadata unavailable') from None


def collect(home: Path, now: int) -> list[tuple[str, str, int, str]]:
    return _collect(home, now, center=False)


def collect_center(home: Path, now: int):
    return _collect(home, now, center=True)


def read_local(now: int) -> list[tuple[str, str, int, str]]:
    return collect(Path.home(), now)


def _identifier(value):
    return isinstance(value, str) and 0 < len(value) <= 512 and value.strip() == value


def remote_rows(peer: str, threads: list, now: int, *, center=False):
    """Map complete t3_thread_list pages. updatedAt is a thread timestamp, not a run end time."""
    if not _identifier(peer) or not isinstance(threads, list):
        raise OSError('Invalid T3 thread list')
    today = int(datetime.fromtimestamp(now, SHANGHAI).replace(
        hour=0, minute=0, second=0, microsecond=0).timestamp())
    latest = {}
    for item in threads:
        if not isinstance(item, dict):
            raise OSError('Invalid T3 thread')
        thread, run, status = item.get('threadId'), item.get('latestRunId'), item.get('status')
        stamp = _seconds(item.get('updatedAt'))
        relation, parent = item.get('relationshipToParent'), item.get('parentThreadId')
        if (not _identifier(thread) or status not in THREAD_STATES or not stamp or stamp < 0
                or 'latestRunId' not in item or (run is not None and not _identifier(run))
                or relation not in (None, 'fork', 'subagent') or (parent is not None and not _identifier(parent))
                or type(item.get('settled')) is not bool or type(item.get('snoozed')) is not bool
                or any(type(item.get(k, False)) is not bool for k in
                       ('waitingForInput', 'blockedOnThreadWait', 'readOnly'))):
            raise OSError('Invalid T3 thread metadata')
        if thread in latest and stamp <= latest[thread][0]:
            continue
        # A repeated thread on a moving page must not revive an older run.
        latest[thread] = (stamp, None)
        if (stamp > now or item['snoozed'] or item['settled'] or item.get('blockedOnThreadWait')
                or relation == 'subagent' or (parent and relation != 'fork')
                or item.get('readOnly') or item.get('delegatedFrom') is not None):
            continue
        # The server also emits "waiting" for autonomous background work.
        # Only its separate pendingRuntimeRequest signal requires user input.
        if status in ('running', 'waiting') and item.get('waitingForInput'):
            state, floor = 'waiting', now - WAIT_AGE
        elif status == 'running':
            state, floor = 'running', now - RUN_AGE
        elif status in ('completed', 'failed') or (center and status == 'interrupted'):
            state, floor = ('done' if status == 'completed' else status), today
        else:
            continue
        if run is None:
            raise OSError('T3 run identity missing')
        if stamp >= floor:
            # The remote list exposes neither visit time nor a trusted title.
            row = (_key(peer, thread, run), state, stamp, 'code')
            latest[thread] = (stamp, row + ('', None) if center else row)
    return sorted((row for _, row in latest.values() if row), key=lambda row: (-row[2], row[0]))
