"""Read-only desktop presence and task indexes. Never open chat or event logs."""
import base64
from contextlib import closing
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import subprocess
from urllib.parse import quote

from collab_local import safe_title, SHANGHAI


APPS = {
    'Grok Bot': ('Grok Bot', 'com.anysphere.sand'),
    'Gemini': ('Gemini', 'com.google.GeminiMacOS'),
    'Muse': ('Muse', 'com.meta.endo'),
    'DeepSeek': ('DeepSeek Harness', 'com.deepseek.dsh'),
    'Antigravity': ('Antigravity', 'com.google.antigravity'),
}
GROK = Path('Library/Application Support/Grok Bot/sand-client-persistence')
DSH = Path('.dsh/storages')
LIMIT = 512
MAX_BYTES = 8 * 1024 * 1024
ACTIVE = 15 * 60
SESSION = re.compile(r'(?:session-)?[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}\.json')


def present(name, home):
    """An old preference, archived database or CLI with a similar name isn't an app."""
    if name not in APPS:
        return False
    roots = [home / 'Applications']
    if home == Path.home():
        roots.append(Path('/Applications'))
    return any((base / (APPS[name][0] + '.app') / 'Contents/Info.plist').is_file()
               for base in roots)


def running_apps():
    """AppKit process presence only. No Automation events or notification access."""
    ids = json.dumps([bundle for _, bundle in APPS.values()])
    script = ('ObjC.import("AppKit"); ' + ids + '.map(function(id) {return '
              '$.NSRunningApplication.runningApplicationsWithBundleIdentifier(id).count'
              ' > 0 ? "1" : "0"}).join("")')
    try:
        result = subprocess.run(['/usr/bin/osascript', '-l', 'JavaScript', '-e', script],
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, timeout=2, check=True)
        flags = result.stdout.strip()
        if len(flags) == len(APPS) and set(flags) <= set(b'01'):
            return {name for name, flag in zip(APPS, flags) if flag == ord('1')}
    except (OSError, subprocess.SubprocessError):
        pass
    return None


def _prefix(home, path):
    if home.is_symlink() or not home.is_dir():
        raise OSError('Unsafe home')
    for part in path.parts:
        home = home / part
        if home.is_symlink() or not home.is_dir():
            raise OSError('Missing local index')
    return home


def _read(path, limit):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW), 'rb') as f:
        before = os.fstat(f.fileno())
        if not stat.S_ISREG(before.st_mode) or not 0 < before.st_size <= limit:
            raise OSError('Invalid metadata file')
        raw = f.read(limit + 1)
        if len(raw) != before.st_size or os.fstat(f.fileno()).st_mtime_ns != before.st_mtime_ns:
            raise OSError('Index changed')
        return raw, int(before.st_mtime)


def _key(*parts):
    if not all(type(p) is str and 0 < len(p) <= 512 for p in parts):
        raise OSError('No usable task identity')
    return hashlib.sha256('\x00'.join(parts).encode()).hexdigest()


def _seconds(ms, now):
    if type(ms) is not int or not 0 < ms // 1000 <= now:
        raise OSError('Invalid activity time')
    return ms // 1000


def _blob(root, key):
    # Grok Bot uses unpadded, lowercase base32 for ordinary slice filenames.
    filename = base64.b32encode(key.encode()).decode().rstrip('=').lower() + '.blob'
    if len(filename) > 240:
        raise OSError('Unsupported index key')
    return root / filename


def _grok(home, now, db):
    root = _prefix(home, GROK)
    # A signed-out app can leave its last roster on disk.
    desktop = json.loads(_read(root.parent / 'desktop-status.json', 4096)[0])
    if type(desktop) is not dict or desktop.get('signedIn') is not True:
        raise OSError('Grok account unavailable')
    slot = _blob(root, 'sand.client.slice.client-meta.account-slot')
    raw, _ = _read(slot, 4096)
    account = json.loads(raw)
    if (type(account) is not dict or account.get('schemaVersion') != 1 or
            type(account.get('value')) is not str or not account['value']):
        raise OSError('No active Grok account')
    key = 'sand.client.slice.account.' + quote(account['value'], safe="~!*()'") + '.roster.last-roster'
    roster, _ = _read(_blob(root, key), MAX_BYTES)
    if _read(slot, 4096)[0] != raw:
        raise OSError('Grok account changed')
    # Select only the roster metadata, never lastEntry, title or sessionPreview.
    ver, kind, count = db.execute("""
        SELECT json_extract(CAST(?1 AS TEXT),'$.schemaVersion'),
               json_type(CAST(?1 AS TEXT),'$.value.rows'),
               json_array_length(CAST(?1 AS TEXT),'$.value.rows')
    """, (roster,)).fetchone()
    if ver != 4 or kind != 'array' or not 0 <= count <= LIMIT:
        raise OSError('Unsupported roster')
    result = []
    for ident, label, hidden, removed, group, owner, unread, wait, since, activity in db.execute("""
        SELECT value->>'$.id', value->>'$.name', value->>'$.isHiddenFromSidebar',
               value->>'$.isRemovedFromSidebar', value->>'$.isGroup', value->>'$.viewerIsOwner',
               json_type(value,'$.hasUnread'), json_type(value,'$.awaitingUserResponse'),
               value->>'$.awaitingUserResponse.since', value->>'$.lastActivityAt'
        FROM json_each(CAST(? AS TEXT),'$.value.rows')
    """, (roster,)):
        if hidden or removed or group or owner == 0:
            continue
        if unread not in ('true', 'false') or wait not in ('null', 'object'):
            raise OSError('Incomplete roster')
        if wait == 'object':
            status, updated = 'waiting', _seconds(since, now)
            # Replacing a question inside the same bot must still trigger a reminder.
            task = _key('grok', account['value'], ident, str(since))
        elif unread == 'true':
            # One unread bot conversation, not N completed jobs.
            status, updated = 'unread', _seconds(activity, now)
            task = _key('grok', account['value'], ident)
        else:
            continue
        result.append((task, status, updated, 'chat', safe_title(label), unread == 'true'))
    return result


def _dsh_session(db, raw, identity, now, modified):
    # The projection is a checkpoint. A turn being open, an approval policy,
    # and the last step ending are not approvals or task completion receipts.
    version, tv, qv, qseq, tseq, prompt, opened, current, active_kind, active_count = db.execute("""
        WITH data AS (SELECT CAST(? AS TEXT) AS doc)
        SELECT doc->>'$.version', doc->>'$.record.rows.timeline.ver',
               doc->>'$.record.rows.userQuestions.ver', doc->>'$.record.rows.userQuestions.seq',
               doc->>'$.record.rows.timeline.seq',
               doc->>'$.record.rows.sessionListMetadata.val.lastPromptAt',
               doc->>'$.record.rows.turnBoundary.val.openTurnStartSeq',
               doc->>'$.record.rows.timeline.val.view.activeTreeId',
               json_type(doc,'$.record.rows.userQuestions.val.questions.active'),
               json_array_length(doc,'$.record.rows.userQuestions.val.questions.active')
        FROM data
    """, (raw,)).fetchone()
    if (version != 7 or tv != 9 or qv != 2 or type(qseq) is not int or qseq != tseq
            or active_kind != 'array' or active_count > LIMIT):
        raise OSError('Unsupported DeepSeek checkpoint')
    if prompt is None:
        return []  # Child/seed sessions without a human turn.
    last_prompt = _seconds(prompt, now)
    if active_count and opened is not None:
        pending = db.execute("""
            SELECT value->>'$.callId'
            FROM json_each(CAST(? AS TEXT),'$.record.rows.userQuestions.val.questions.active')
            WHERE value->>'$.state'='open' LIMIT ?
        """, (raw, LIMIT)).fetchall()
        if pending:
            return [(_key('dsh', identity, call), 'waiting', last_prompt, 'chat', '', None)
                    for call, in pending]
    if current is None:
        return []
    tasks = db.execute("""
        SELECT tree.value->>'$.title', item.value->>'$.status', item.value->>'$.updatedAt'
        FROM json_each(CAST(? AS TEXT),'$.record.rows.timeline.val.view.trees') AS tree,
             json_each(tree.value,'$.tasks') AS item
        WHERE tree.value->>'$.id'=? LIMIT ?
    """, (raw, current, LIMIT + 1)).fetchall()
    if len(tasks) > LIMIT or any(status not in ('pending', 'active', 'done', 'retired',
                                                'blocked', 'paused') for _, status, _ in tasks):
        raise OSError('Unsupported task tree')
    # The active board counts once, regardless of how many subtasks it contains.
    events = [(status, _seconds(at, now)) for _, status, at in tasks if status != 'retired']
    stopped = [at for status, at in events if status in ('blocked', 'paused')]
    working = [at for status, at in events if status == 'active']
    if stopped:
        state, updated = 'interrupted', max(stopped)
    elif working and opened is not None and now - ACTIVE <= modified <= now:
        state, updated = 'running', max(working)
    elif events and all(status == 'done' for status, _ in events):
        state, updated = 'done', max(at for _, at in events)
    else:
        return []
    if (state == 'done' and datetime.fromtimestamp(updated, SHANGHAI).date()
            != datetime.fromtimestamp(now, SHANGHAI).date()):
        return []
    return [(_key('dsh', identity, current), state, updated, 'board', safe_title(tasks[0][0]), None)]


def _deepseek(home, now, db):
    root = _prefix(home, DSH / 'session_projcache/sessions')
    workspace, _ = _read(home / DSH / 'workspace.json', 512 * 1024)
    if db.execute("SELECT json_type(CAST(? AS TEXT),'$.global.archivedSessionIds')",
                  (workspace,)).fetchone()[0] != 'array':
        raise OSError('No archive metadata')
    archives = {key for key, in db.execute(
        "SELECT value FROM json_each(CAST(? AS TEXT),'$.global.archivedSessionIds')", (workspace,))}
    rows, budget, total = [], MAX_BYTES, 0
    for file in root.iterdir():
        if (not SESSION.fullmatch(file.name) or file.stem in archives
                or file.stem.removeprefix('session-') in archives):
            continue
        total += 1
        if total > LIMIT:
            raise OSError('Session limit')
        raw, modified = _read(file, budget)
        budget -= len(raw)
        rows.extend(_dsh_session(db, raw, file.stem, now, modified))
    return rows


def collect_center(name, home, now):
    reader = {'Grok Bot': _grok, 'DeepSeek': _deepseek}.get(name)
    if not reader:
        # Gemini and Muse expose no independent task-state index here. Historical
        # Antigravity data cannot establish that current app's task state either.
        raise OSError('No supported task metadata')
    try:
        with closing(sqlite3.connect(':memory:')) as db:
            db.execute('PRAGMA query_only=ON')
            db.execute('PRAGMA temp_store=MEMORY')
            return reader(home, now, db)
    except (OSError, sqlite3.Error, ValueError, TypeError, OverflowError):
        raise OSError('Desktop task metadata unavailable') from None
