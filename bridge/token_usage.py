"""Read Token Monitor's iCloud Drive sync-v1 snapshots, without invoking a collector."""
import asyncio
from collections import Counter
from datetime import datetime, timedelta
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import struct
import tempfile
from zoneinfo import ZoneInfo

SHANGHAI = ZoneInfo('Asia/Shanghai')
SYNC_ROOT = (Path.home() / 'Library/Mobile Documents/com~apple~CloudDocs'
             / 'Token Monitor/sync-v1')
FRESH_SECONDS = 15
RETRY_SECONDS = 10
PENDING_SECONDS = 3
PREVIEW = Path.home() / 'Library/Caches/ESP-Jesnieco-Build/usage-preview.bin'
PARTIAL, STALE, TOOL_GAP = 1, 2, 4
FRAME = struct.Struct('<4sBBBB7Q3Q12s12s12sBB')
MAX_DOC = 2 * 1024 * 1024
INVALID = (OSError, ValueError, TypeError, KeyError, OverflowError, RecursionError)

# Only these public display names may leave the Mac. No workspace, model or
# account identifiers, paths, raw diagnostics or imported labels are forwarded.
CLIENTS = {
    'codex': 'Codex', 'hermes': 'Hermes', 'dsh': 'DSH', 'claude': 'Claude',
    'opencode': 'OpenCode', 'gemini': 'Gemini', 'cursor': 'Cursor',
    'workbuddy': 'WorkBuddy', 'copilot': 'Copilot', 'openclaw': 'OpenClaw',
    'antigravity': 'Antigravity', 'antigravity-extension': 'Antigravity',
    'antigravity-cli': 'Antigravity', 'qwen': 'Qwen', 'kimi': 'Kimi',
    'pi': 'Pi', 'lmstudio': 'LMStudio', 'grok': 'Grok', 'muse': 'Muse',
    'amp': 'Amp', 'trae': 'Trae', 'cline': 'Cline', 'zed': 'Zed',
}


def _count(value):
    if type(value) is not int or not 0 <= value < (1 << 64):
        raise ValueError('Invalid token count')
    return value


def _require(test):
    if not test:
        raise ValueError('Invalid sync snapshot')


def _object(value):
    _require(isinstance(value, dict))
    return value


def _identifier(value):
    _require(isinstance(value, str) and 0 < len(value) <= 512 and value == value.strip()
             and not re.search(r'[\x00-\x1f\x7f/\\]', value))
    return hashlib.sha256(value.encode('utf-8')).hexdigest()


def _revision(value, minimum=1):
    _require(type(value) is int and minimum <= value < 2**53)
    return value


def _time(value):
    stamp = datetime.fromisoformat(value)
    _require(stamp.tzinfo is not None)
    return stamp.astimezone(SHANGHAI)


def _documents(directory, prefix):
    # Exclude e.g. iCloud conflict copies and arbitrary JSON in the same folder.
    pattern = re.compile(prefix + r'-([a-f0-9]{64})\.json')
    _require(not directory.is_symlink())
    pending = set()
    found = {}
    for path in directory.iterdir():
        matched = pattern.fullmatch(path.name)
        if matched:
            found[matched[1]] = path
        elif path.name.startswith('.') and path.name.endswith('.icloud'):
            placeholder = pattern.fullmatch(path.name[1:-7])
            if placeholder:
                pending.add(placeholder[1])
    for digest in pending - found.keys():
        found[digest] = directory / f'{prefix}-{digest}.json'
    return found


def _document(path, digest, kind, id_field):
    # Do not follow symlinks or block on a FIFO. Keep one file open across
    # validation and parsing so atomic iCloud replacements cannot mix revisions.
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as f:
        info = os.fstat(f.fileno())
        _require(stat.S_ISREG(info.st_mode) and 0 < info.st_size <= MAX_DOC)
        raw = f.read(MAX_DOC + 1)
    _require(len(raw) == info.st_size)
    doc = _object(json.loads(raw))
    _require(doc['schemaVersion'] == 1 and doc['kind'] == kind
             and _identifier(doc[id_field]) == digest)
    return doc


def _history(record, first):
    """Six completed days. No activity on a date is normal in a sparse series."""
    values = [0] * 6
    history = _object(record['history'])
    _require(record.get('historyAvailable') is not False)
    daily = history.get('daily')
    totals = history.get('dailyTotals')
    _require(isinstance(daily, list) or isinstance(totals, list))
    for rows in (totals, daily):
        if rows is None:
            continue
        _require(isinstance(rows, list))
        seen = set()
        for row in rows:
            day = datetime.fromisoformat(row['date']).date()
            i = (day - first).days
            if 0 <= i < 6:
                _require(i not in seen)
                seen.add(i)
                values[i] = _count(row['tokens'])
    summary = _object(history.get('summary', {}))
    incomplete = (summary.get('activeDaysComplete') is False or
                  (history.get('dailyTotalsOmitted') is True and not totals))
    return values, incomplete


def _today(record, now):
    window = record['periodWindows']['today']
    _require(window['key'] == now.date().isoformat() and _time(window['endsAt']) > now)
    period = _object(record['today'])
    total = _count(period['totalTokens'])
    clients = Counter()
    for key, amount in _object(period.get('clients', {})).items():
        if _count(amount):
            clients[CLIENTS.get(key, 'Other')] += amount
    missing = total - sum(clients.values())
    _require(missing >= 0)
    if missing:
        clients['Other'] += missing
    updated = _time(record['updatedAt'])
    received = _time(record.get('receivedAt') or record['updatedAt'])
    _require(updated.date() == now.date() and max(updated, received) <= now + timedelta(minutes=5))
    interval = record.get('syncUploadIntervalMs', 0)
    interval = interval if interval in (600000, 1200000, 1800000) else 0
    flags = STALE if now - received > timedelta(milliseconds=max(600000, interval * 2)) else 0
    if missing:
        flags |= PARTIAL
    # A device can be synced even when one of its tracked tools cannot be read.
    health = _object(_object(record.get('clientHealth', {})).get('clients', {}))
    if (any(s in ('missing', 'error', 'failed') for s in _object(record.get('clientStatus', {})).values())
            or any(_object(v).get('overall') in ('unavailable', 'attention') or
                   _object(v.get('collection', {})).get('state') == 'failed' for v in health.values())):
        flags |= TOOL_GAP
    return updated, total, clients, flags


def _encode(days, clients, latest, flags, active, expected):
    other = clients.pop('Other', 0)
    rows = sorted(clients.items(), key=lambda pair: (-pair[1], pair[0]))
    if other or len(rows) > 3:
        rows = rows[:2] + [('Other', other + sum(count for _, count in rows[2:]))]
    rows += [('', 0)] * (3 - len(rows))
    _count(sum(days))
    _require(0 < active <= expected <= 255 and sum(x for _, x in rows) == days[6])
    return FRAME.pack(b'TOK2', flags, latest.weekday(), latest.hour, latest.minute, *days,
                      *(count for _, count in rows), *(name.encode('ascii') for name, _ in rows),
                      active, expected)


class SyncReader:
    """A single serial reader. Retain only revision floors and hashed IDs in memory."""
    def __init__(self, root):
        self.root = root
        self.seen = {}
        self.removed = {}

    def _deletions(self):
        # A broken deletion document must never silently resurrect a device.
        for digest, path in _documents(self.root / 'deletions', 'writer').items():
            doc = _document(path, digest, 'device-deletions', 'writerId')
            _require(doc['revision']['writerId'] == doc['writerId'])
            _revision(doc['revision']['counter'])
            _require(isinstance(doc['deletions'], list) and len(doc['deletions']) <= 512)
            targets = {}
            for item in doc['deletions']:
                key = _identifier(item['targetDeviceId'])
                _require(key not in targets)
                targets[key] = _revision(item['targetDeviceRevision'], 0)
            for key, revision in targets.items():
                self.removed[key] = max(self.removed.get(key, 0), revision)

    def read(self, now):
        now = now.astimezone(SHANGHAI)
        first = now.date() - timedelta(days=6)
        self._deletions()
        files = _documents(self.root / 'devices', 'device')
        days = [0] * 7
        clients = Counter()
        active = expected = flags = 0
        latest = None
        for key in set(files) | self.seen.keys():
            floor = self.seen.get(key, 0)
            retired = self.removed.get(key, -1)
            try:
                doc = _document(files[key], key, 'device', 'deviceId')
                revision = _revision(doc['revision'])
                _require(revision >= floor)
                if revision <= retired:
                    continue
                record = _object(doc['record'])
                _require(record['deviceId'] == doc['deviceId'])
                self.seen[key] = revision
            except INVALID:
                if retired < floor or retired < 0:
                    flags |= PARTIAL
                    expected += 1
                continue
            expected += 1
            try:
                history, incomplete = _history(record, first)
            except INVALID:
                flags |= PARTIAL
            else:
                if incomplete:
                    flags |= PARTIAL
                for i, value in enumerate(history):
                    days[i] += value
            try:
                stamp, total, amounts, health = _today(record, now)
            except INVALID:
                flags |= PARTIAL
                continue
            latest = max(latest, stamp) if latest else stamp
            days[6] += total
            clients.update(amounts)
            flags |= health
            active += 1
        # Multi-device mode should remain distinguishable from a local-only result
        # even after a restart with just one file present in iCloud Drive.
        _require(active)
        if active < 2 or active < expected:
            flags |= PARTIAL
        return _encode(days, clients, latest, flags, active, expected)


def _now():
    return datetime.now(SHANGHAI)


def _save_preview(path, now, frame):
    """Optional foreground handoff. Store only the dated device payload."""
    _require(not path.parent.is_symlink() and not path.parent.stat().st_mode & 0o077)
    _require(len(frame) == FRAME.size and frame[:4] == b'TOK2')
    body = now.date().isoformat().encode('ascii') + frame
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        f.write(hashlib.sha256(body).digest() + body)
    os.replace(f.name, path)


def _preview(path, now):
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as f:
            info = os.fstat(f.fileno())
            _require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()
                     and not info.st_mode & 0o077 and info.st_size == 42 + FRAME.size)
            data = f.read(info.st_size)
        body = data[32:]
        _require(len(data) == info.st_size and data[:32] == hashlib.sha256(body).digest()
                 and body[:10] == now.date().isoformat().encode('ascii'))
        frame = bytearray(body[10:])
        _require(frame[:4] == b'TOK2' and frame[5] == now.weekday())
        frame[4] |= STALE
        return 200, bytes(frame)
    except INVALID:
        return 503, b''


class UsageCache:
    """One background read at a time. Missing data never becomes a zero report."""
    def __init__(self, root=SYNC_ROOT, preview=PREVIEW):
        self.reader = SyncReader(root)
        self.preview = preview
        self.blocked = False
        self.pending_until = 0.
        self.task = self.frame = self.captured = None
        self.retry_at = 0.

    async def _refresh(self, started):
        try:
            frame = await asyncio.to_thread(self.reader.read, started)
            self.preview = None  # Never revert a working live feed to an older handoff.
            captured = _now()
            if started.date() == captured.date():
                self.frame, self.captured = frame, captured
        except INVALID as exc:
            self.blocked = isinstance(exc, PermissionError)
            self.retry_at = asyncio.get_running_loop().time() + RETRY_SECONDS
        finally:
            self.task = None

    def read(self):
        now = _now()
        if self.frame:
            if self.captured.date() == now.date() and 0 <= (now - self.captured).total_seconds() < FRESH_SECONDS:
                return 200, self.frame
            self.frame = self.captured = None
        tick = asyncio.get_running_loop().time()
        if self.task is None and tick >= self.retry_at:
            self.pending_until = tick + PENDING_SECONDS
            self.task = asyncio.create_task(self._refresh(now))
        # A macOS consent prompt can hold iterdir indefinitely. Leave that
        # single read in flight so granting permission recovers automatically.
        if self.task and tick < self.pending_until:
            return 202, b''
        if self.preview and (self.task or self.blocked):
            return _preview(self.preview, now)
        return 503, b''

    async def get(self):
        # Most snapshots are resident on disk. Wait briefly so warm iCloud
        # reads need just one HTTP request, without blocking other clients.
        response = self.read()
        if response[0] == 202 and self.task is not None:
            done, _ = await asyncio.wait([self.task], timeout=0.5)
            if done:
                return self.read()
        return response

    async def close(self):
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
        self.frame = self.captured = None


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description='Prepare a same-day offline dashboard preview')
    parser.add_argument('--preview', action='store_true', required=True)
    parser.parse_args()
    stamp = _now()
    payload = SyncReader(SYNC_ROOT).read(stamp)
    _require(stamp.date() == _now().date())
    _save_preview(PREVIEW, stamp, payload)
    print(f'Prepared delayed preview for {stamp.date()} ({payload[-2]}/{payload[-1]} devices)')
