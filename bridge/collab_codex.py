"""Local Codex metadata only. Never read rollouts, prompts, previews or tool payloads."""
from contextlib import contextmanager, closing
from datetime import datetime
import hashlib
from pathlib import Path
import sqlite3
import stat
import time
from zoneinfo import ZoneInfo

from collab_local import safe_title

SHANGHAI = ZoneInfo('Asia/Shanghai')
ACTIVE_SECONDS = 15 * 60
PENDING_SECONDS = 24 * 3600
MAX_THREADS = 128
Row = tuple[str, str, int, str]


def present(home: Path) -> bool:
    root = home / '.codex'
    return (not home.is_symlink() and not root.is_symlink() and
            any(p.is_file() and not p.is_symlink() and not p.parent.is_symlink()
                for p in (root/'state_5.sqlite', root/'sqlite/codex.db', root/'sqlite/codex-dev.db')))


@contextmanager
def _open(path: Path):
    # SQLite follows symlinks even in mode=ro, including for WAL sidecars.
    if path.parent.is_symlink() or not stat.S_ISREG(path.lstat().st_mode):
        raise OSError('Unsafe Codex database')
    sidecars = set()
    for suffix in ('-wal', '-shm', '-journal'):
        try:
            mode = path.with_name(path.name + suffix).lstat().st_mode
        except FileNotFoundError:
            continue
        if not stat.S_ISREG(mode):
            raise OSError('Unsafe Codex sidecar')
        sidecars.add(suffix)
    # A live WAL must be visible. Do not let SQLite create a missing shm file.
    if ('-wal' in sidecars) != ('-shm' in sidecars) or '-journal' in sidecars:
        raise OSError('Codex database busy')
    options = '?mode=ro' if sidecars else '?mode=ro&immutable=1'
    with closing(sqlite3.connect(path.absolute().as_uri() + options, uri=True, timeout=0.05)) as db:
        db.execute('PRAGMA query_only=ON')
        db.execute('PRAGMA trusted_schema=OFF')
        db.execute('PRAGMA temp_store=MEMORY')
        deadline = time.monotonic() + 0.25
        db.set_progress_handler(lambda: time.monotonic() >= deadline, 1000)
        db.execute('BEGIN')
        yield db


def _key(identity):
    if isinstance(identity, str) and 0 < len(identity) <= 128:
        return hashlib.sha256(identity.encode()).hexdigest()
    return None


def _valid(stamp, now):
    return type(stamp) is int and 0 < stamp <= now


def _candidates(state, center, today, now):
    # threads.title may be a verbatim copy of the initial prompt. Only the
    # separate user/desktop name is eligible, with no title fallback.
    name, receipt, join, older = 'NULL', 'NULL,NULL', '', ''
    if center:
        if 'name' in {r[1] for r in state.execute('PRAGMA table_info(threads)')}:
            name = 'CASE WHEN length(t.name) BETWEEN 1 AND 40 THEN t.name END'
        columns = {r[1] for r in state.execute('PRAGMA table_info(thread_read_receipts)')}
        if {'thread_id', 'first_unread_turn', 'last_published_turn'} <= columns:
            join = 'LEFT JOIN thread_read_receipts r ON r.thread_id=t.id'
            receipt = 'r.first_unread_turn,r.last_published_turn'
            older = 'OR r.first_unread_turn IS NOT NULL'
    return state.execute(f"""
        SELECT t.id,t.thread_source,{name},{receipt} FROM threads AS t {join}
        WHERE (t.updated_at>=? {older}) AND t.updated_at<=? AND t.archived=0 AND t.agent_path IS NULL
            AND t.source IN ('vscode', 'cli', 'exec') AND t.thread_source IN ('user', 'automation')
            AND NOT EXISTS (SELECT 1 FROM thread_spawn_edges WHERE child_thread_id=t.id)
        ORDER BY t.updated_at DESC, t.id DESC LIMIT ?
    """, (min(today, now-(PENDING_SECONDS if center else ACTIVE_SECONDS)), now, MAX_THREADS))


def _unread(history, thread, turn, first, published):
    # The receipts and turns live in different SQLite snapshots. Refuse stale
    # receipts instead of assigning the last answer's status to a new turn.
    if published != turn or not _key(turn):
        return None
    if first is None:
        return False
    if first == turn:
        return True
    if _key(first) and history.execute(
            "SELECT 1 FROM thread_turns WHERE thread_id=? AND turn_id=? LIMIT 1",
            (thread, first)).fetchone():
        return True
    return None


def _threads(root, today, now, runs, *, center):
    # updated_at is a bounded candidate index only. Renames and other changes
    # to a thread cannot start, finish or keep a task alive.
    with _open(root / 'state_5.sqlite') as state, _open(root / 'thread_history_1.sqlite') as history:
        history.execute('SELECT thread_id, status, started_at, completed_at FROM thread_turns LIMIT 0')
        candidates = _candidates(state, center, today, now)
        # If an automation has a local thread, its latest turn (including
        # interruption or archival) takes precedence over the desktop inbox.
        result = {}
        for identity, row in runs.items():
            known = state.execute("""
                SELECT 1 FROM threads WHERE id=?1
                UNION ALL SELECT 1 FROM thread_spawn_edges WHERE child_thread_id=?1 LIMIT 1
            """, (identity,)).fetchone()
            if not known:
                result[row[0]] = row
        for identity, source, name, first, published in candidates:
            key = _key(identity)
            if not key:
                continue
            turn = history.execute("""
                SELECT turn_id, status, started_at, completed_at, root_turn_id
                FROM thread_turns WHERE thread_id=? ORDER BY rollout_ordinal DESC LIMIT 1
            """, (identity,)).fetchone()
            if not turn:
                continue
            turn_id, status, start, end, parent = turn
            if parent not in (None, turn_id) or not _valid(start, now):
                continue
            unread = None
            if status in ('completed', 'failed') or (center and status == 'interrupted'):
                if not _valid(end, now) or end < start:
                    continue
                if center and status == 'completed':
                    unread = _unread(history, identity, turn_id, first, published)
                if end < today and unread is not True:
                    continue
                label = 'done' if status == 'completed' else status
                stamp = end
            elif status == 'inProgress' and end is None:
                item = history.execute("""
                    SELECT created_at_ms, started_at_ms, completed_at_ms FROM thread_items
                    WHERE thread_id=? AND turn_id=? ORDER BY rollout_ordinal DESC LIMIT 1
                """, (identity, turn_id)).fetchone()
                stamp = start
                for ms in item or ():
                    if type(ms) is int and stamp <= ms // 1000 <= now:
                        stamp = ms // 1000
                label = 'running'
                pending = runs.get(identity)
                if (center and source == 'automation' and pending
                        and pending[1] in ('waiting', 'approval') and pending[2] >= start):
                    label, stamp = pending[1:3]
                if label == 'running' and now - stamp > ACTIVE_SECONDS:
                    continue
            else:
                continue
            kind = 'automation' if source == 'automation' else 'code'
            if center:
                if not _key(turn_id):
                    continue
                key = hashlib.sha256((identity + '\0' + turn_id).encode()).hexdigest()
                result[key] = (key, label, stamp, kind, safe_title(name), unread)
            else:
                result[key] = (key, label, stamp, kind)
        return result


def _automation_runs(path, today, now, *, center):
    # Local catalog timestamps, scheduled jobs and unread inbox flags do not
    # establish execution. Admit only explicitly named run states.
    states = {'RUNNING': 'running', 'IN_PROGRESS': 'running', 'FAILED': 'failed',
              'COMPLETED': 'done', 'SUCCEEDED': 'done', 'WAITING_FOR_APPROVAL': 'waiting',
              'WAITING_FOR_INPUT': 'waiting'}
    result = {}
    if center:
        states.update(WAITING_FOR_APPROVAL='approval', INTERRUPTED='interrupted')
    with _open(path) as db:
        columns = {r[1] for r in db.execute('PRAGMA table_info(automation_runs)')} if center else set()
        read = 'read_at' if 'read_at' in columns else 'NULL'
        unread_clause = ("OR (read_at IS NULL AND status IN ('COMPLETED','SUCCEEDED'))"
                         if 'read_at' in columns else '')
        rows = db.execute(f"""
            SELECT thread_id, status, created_at, updated_at, {read} FROM automation_runs
            WHERE (updated_at>=? {unread_clause}) AND updated_at<=? ORDER BY updated_at DESC LIMIT ?
        """, (1000 * min(today, now-(PENDING_SECONDS if center else ACTIVE_SECONDS)),
              now*1000 + 999, MAX_THREADS))
        for identity, status, start, end, read_at in rows:
            key, label = _key(identity), states.get(status)
            if not key or not label or type(start) is not int or type(end) is not int or not 0 < start <= end:
                continue
            stamp = end // 1000
            unread = None
            if 'read_at' in columns and label == 'done':
                if read_at is None:
                    unread = True
                elif type(read_at) is int and start <= read_at <= now*1000+999:
                    unread = False
            if label in ('running', 'waiting', 'approval'):
                if now - stamp > (PENDING_SECONDS if center and label != 'running' else ACTIVE_SECONDS):
                    continue
            elif start // 1000 < today and unread is not True:
                continue  # Do not resurrect an old run when its inbox row is edited.
            row = (key, label, stamp, 'automation')
            result[identity] = row + ('', unread) if center else row
    return result


def _collect(home, now, *, center):
    root = home / '.codex'
    if home.is_symlink() or root.is_symlink():
        raise OSError('Unsafe Codex root')
    today = int(datetime.fromtimestamp(now, SHANGHAI).replace(
        hour=0, minute=0, second=0, microsecond=0).timestamp())
    runs = None
    for name in ('codex.db', 'codex-dev.db'):
        try:
            runs = _automation_runs(root / 'sqlite' / name, today, now, center=center)
            break
        except (OSError, sqlite3.Error):
            continue
    try:
        rows = _threads(root, today, now, runs or {}, center=center).values()
    except (OSError, sqlite3.Error):
        if runs is None or (center and not runs and (root/'state_5.sqlite').exists()):
            raise OSError('Codex turn metadata unavailable') from None
        rows = runs.values()
    return sorted(rows, key=lambda r: (-r[2], r[0]))


def collect(home: Path, now: int) -> list[Row]:
    """Return one anonymized latest turn per main thread, with timestamps in epoch seconds."""
    return _collect(home, now, center=False)


def collect_center(home: Path, now: int):
    """Use explicit read receipts and per-turn keys only in the unlocked task view."""
    return _collect(home, now, center=True)
