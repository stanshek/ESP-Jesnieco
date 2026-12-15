"""Local task metadata only. No prompts, transcripts, process checks or agent calls."""
from contextlib import closing
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import time
from zoneinfo import ZoneInfo

SHANGHAI = ZoneInfo('Asia/Shanghai')
MAX_ROWS = 1024
MAX_JSON = 128 * 1024
MAX_BYTES = 8 * 1024 * 1024
CRON_STALE = 2 * 3600  # Hermes LIVE_OWNER_STALE_CLAIM_FLOOR_SECONDS
BOARD_STALE = 15 * 60  # Default claim lifetime when the record lacks a lease.
CODE_STALE = 2 * 3600
Row = tuple[str, str, int, str]


def safe_title(value):
    """Accept a short, dedicated name field only; never pass a message or preview."""
    if not isinstance(value, str) or not 1 <= len(value) <= 40:
        return ''
    # Reject the entire name rather than truncating a path or a credential.
    if not re.fullmatch(r'[\u3400-\u9fffA-Za-z0-9 ()（）·、，,._+\-]+', value):
        return ''
    if re.search(r'[A-Za-z0-9_.-]{24,}|[0-9]{6,}|[A-Za-z0-9]\.[a-zA-Z]{2,}'
                 r'|(?:^|[^a-z0-9])(?:sk|ghp|gho|xoxb|xoxp|github_pat|AIza)[_-]|AKIA'
                 r'|(?:api[ _-]?key|bearer|password|secret|token(?! monitor\b)[ _-]?[a-z0-9]{6,}|'
                 r'pin[ _-]?\d|密码|密钥|令牌|验证码|口令)', value, re.I):
        return ''
    return ' '.join(value.split())


def present(home: Path) -> bool:
    root = home / '.hermes'
    return (not home.is_symlink() and not root.is_symlink() and
            any(p.is_file() and not p.is_symlink() and not p.parent.is_symlink()
                for p in (root/'cron/executions.db', root/'kanban.db')))


def _midnight(now):
    return int(datetime.fromtimestamp(now, SHANGHAI).replace(
        hour=0, minute=0, second=0, microsecond=0).timestamp())


def _key(kind, identity):
    if not isinstance(identity, str) or not 0 < len(identity) <= 512:
        raise ValueError('Invalid task identity')
    return hashlib.sha256((kind + '\0' + identity).encode()).hexdigest()


def _rows(path, query, *, fields=None):
    if path.parent.is_symlink() or not stat.S_ISREG(path.lstat().st_mode):
        raise OSError('Unsafe database')
    sidecars = set()
    for suffix in ('-wal', '-shm', '-journal'):
        try:
            mode = path.with_name(path.name + suffix).lstat().st_mode
        except FileNotFoundError:
            continue
        if not stat.S_ISREG(mode):
            raise OSError('Unsafe database sidecar')
        sidecars.add(suffix)
    # Read a live WAL only with its existing index. Never create a sidecar.
    if sidecars and sidecars != {'-wal', '-shm'}:
        raise OSError('Database busy')
    uri = path.absolute().as_uri() + ('?mode=ro' if sidecars else '?mode=ro&immutable=1')
    with closing(sqlite3.connect(uri, uri=True, timeout=0.05)) as db:
        db.execute('PRAGMA query_only=ON')
        db.execute('PRAGMA trusted_schema=OFF')
        db.execute('PRAGMA temp_store=MEMORY')
        db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 2 * 1024 * 1024)
        deadline = time.monotonic() + 0.25
        db.set_progress_handler(lambda: time.monotonic() >= deadline, 1000)
        if fields:
            table, names = fields  # Fixed schema identifiers from the two ledger adapters.
            columns = {r[1] for r in db.execute(f'PRAGMA table_info({table})')}
            query = query.replace('/* fields */', ''.join(
                ', ' + (name if name in columns else 'NULL') for name in names))
        return db.execute(query, (MAX_ROWS,)).fetchall()


def _epoch(value):
    if isinstance(value, str) and len(value) <= 48:
        stamp = datetime.fromisoformat(value)
        if stamp.tzinfo is not None:
            return int(stamp.timestamp())
    raise ValueError('Missing execution timestamp')


def _job_names(path):
    """Optional, bounded catalog. A missing label never hides an execution."""
    try:
        if path.parent.is_symlink():
            return {}
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW), 'rb') as f:
            info = os.fstat(f.fileno())
            if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= MAX_JSON:
                return {}
            raw = f.read(info.st_size + 1)
            if len(raw) != info.st_size or os.fstat(f.fileno()).st_mtime_ns != info.st_mtime_ns:
                return {}
        # Hermes can copy a default label from other data when the name was
        # omitted. Suppress repeated strings. Never synthesize a name ourselves.
        catalog = json.loads(raw)
        jobs = catalog.get('jobs') if isinstance(catalog, dict) else None
        if not isinstance(jobs, list) or len(jobs) > MAX_ROWS:
            return {}
        names = {}
        for job in jobs:
            if not isinstance(job, dict):
                continue
            key, name = job.get('id'), job.get('name')
            if not isinstance(key, str) or not 0 < len(key) <= 512:
                continue
            title = safe_title(name)
            if key in names or not title or title == key or len(title) > 24:
                names[key] = ''
                continue
            label = json.dumps(name, ensure_ascii=False)[:-1]
            names[key] = title if json.dumps(job, ensure_ascii=False).count(label) == 1 else ''
        return names
    except (OSError, ValueError, OverflowError, RecursionError):
        return {}


def _cron(path, midnight, now, *, center=False):
    # One ledger row per execution. A schedule, claim, missed slot, cancellation
    # or notification delivery is not an execution result.
    records = _rows(path, """
        SELECT id, status, started_at, progress_at, finished_at /* fields */ FROM executions
        WHERE status IN ('completed','failed','running')
        ORDER BY unixepoch(coalesce(finished_at,progress_at,started_at)) DESC LIMIT ?
    """, fields=('executions', ('job_id',)) if center else None)
    names = _job_names(path.with_name('jobs.json')) if center and any(r[5] for r in records) else {}
    result = []
    for identity, status, started, progress, finished, *extra in records:
        if status == 'running':
            updated = _epoch(progress or started)
            if finished is not None or updated < now - CRON_STALE:
                continue
        else:
            updated = _epoch(finished)
            if updated < midnight:
                continue
            status = 'done' if status == 'completed' else 'failed'
        if 0 < updated <= now and (started is None or 0 < _epoch(started) <= updated):
            row = (_key('job', identity), status, updated, 'job')
            # Delivery success does not establish that the user saw a result.
            result.append(row + (names.get(extra[0], ''), None) if center else row)
    return result


def _board(path, midnight, now, *, center=False):
    # Backlog and future scheduled work are not requests for attention.
    records = _rows(path, """
        SELECT id, status, coalesce(completed_at,last_heartbeat_at,started_at,created_at),
               completed_at, claim_expires /* fields */
        FROM tasks WHERE status IN ('running','blocked','review','done','failed')
        ORDER BY 3 DESC LIMIT ?
    """, fields=('tasks', ('title', 'block_kind')) if center else None)
    result = []
    for identity, status, updated, completed, expires, *extra in records:
        if type(updated) is not int or not 0 < updated <= now:
            continue
        if status in ('done', 'failed'):
            if completed is None or updated < midnight:
                continue
        elif completed is not None:
            continue
        elif status == 'running':
            if expires is None:
                if updated < now - BOARD_STALE:
                    continue
            elif type(expires) is not int or expires <= now:
                continue
        else:
            if center and status == 'blocked' and extra[1] not in (None, 'needs_input'):
                continue  # An automatic dependency or retry is not a user request.
            status = 'waiting'  # Persistent explicit review or block, including overnight.
        row = (_key('board', identity), status, updated, 'board')
        result.append(row + (safe_title(extra[0]), None) if center else row)
    return result


def _hermes(home, now, *, center):
    root = home / '.hermes'
    if home.is_symlink() or root.is_symlink():
        raise OSError('Unsafe Hermes root')
    result, available = [], False
    midnight = _midnight(now)
    for reader, path in ((_cron, root / 'cron/executions.db'), (_board, root / 'kanban.db')):
        try:
            result.extend(reader(path, midnight, now, center=center))
            available = True
        except (OSError, sqlite3.Error, ValueError, OverflowError):
            continue
    if not available:
        raise OSError('Hermes task metadata unavailable')
    return sorted(result, key=lambda row: (-row[2], row[0]))


def collect_hermes(home: Path, now: int) -> list[Row]:
    return _hermes(home, now, center=False)


def collect_center(home: Path, now: int):
    return _hermes(home, now, center=True)


def _claude(home, now):
    root = home / '.claude'
    tasks = root / 'tasks'
    if home.is_symlink() or root.is_symlink() or tasks.is_symlink():
        raise OSError('Unsafe task directory')
    midnight = _midnight(now)
    deadline = time.monotonic() + 0.75
    entries, budget = MAX_ROWS, MAX_BYTES
    result = []

    def scan(directory):
        nonlocal entries
        with os.scandir(directory) as children:
            for child in children:
                entries -= 1
                if entries < 0 or time.monotonic() >= deadline or child.is_symlink():
                    raise OSError('Unsafe or oversized task list')
                yield child

    # A task ID is only unique inside its list. No project transcripts are read.
    for folder in scan(tasks):
        if not folder.is_dir(follow_symlinks=False):
            continue
        for entry in scan(folder.path):
            if not entry.name.endswith('.json') or not entry.name[:-5].isdecimal():
                continue
            with os.fdopen(os.open(entry.path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW), 'rb') as f:
                info = os.fstat(f.fileno())
                if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= min(MAX_JSON, budget):
                    raise OSError('Invalid task file')
                updated = int(info.st_mtime)
                if not min(midnight, now - CODE_STALE) <= updated <= now:
                    continue
                raw = f.read(info.st_size + 1)
                if len(raw) != info.st_size or os.fstat(f.fileno()).st_mtime_ns != info.st_mtime_ns:
                    raise OSError('Task changed during read')
            budget -= len(raw)
            task = json.loads(raw)
            if not isinstance(task, dict) or task.get('id') != entry.name[:-5]:
                raise ValueError('Invalid task')
            status = task.get('status')
            if status in ('completed', 'failed') and updated >= midnight:
                state = 'done' if status == 'completed' else 'failed'
            elif status in ('in_progress', 'pending') and updated >= now - CODE_STALE:
                state = 'running' if status == 'in_progress' else 'waiting'
            else:
                continue
            key = _key('code', folder.name + '\0' + task['id'])
            result.append((key, state, updated, 'code'))
    return sorted(result, key=lambda row: (-row[2], row[0]))


def collect_claude(home: Path, now: int) -> list[Row]:
    """An existing empty task store is observable. A binary or old config alone is not."""
    try:
        return _claude(home, now)
    except (OSError, ValueError, OverflowError, RecursionError):
        raise OSError('Claude Code task metadata unavailable') from None
