"""Read-only collaboration snapshot for the device and spoken briefing."""
import asyncio
from dataclasses import dataclass
from datetime import datetime
import hashlib
from pathlib import Path
import struct
import threading
from zoneinfo import ZoneInfo


SHANGHAI = ZoneInfo('Asia/Shanghai')
FRESH_SECONDS = 12
READ_SECONDS = 4.5
NAMES = ('Codex', 'Claude Code', 'Hermes', 'T3 Code')
T3 = 3
STATES = {'running': 2, 'waiting': 3, 'failed': 4, 'done': 5}
KINDS = {'chat': 1, 'automation': 2, 'job': 3, 'board': 4, 'code': 5}
HEADER = struct.Struct('<4sBB2xI')
ROW = struct.Struct('<BB5HBBBxI')


def _now():
    return datetime.now(SHANGHAI)


def _collect(index, home, now):
    # Failure to load an adapter affects only its own source.
    if index == 0:
        from collab_codex import collect
    elif index == 1:
        from collab_local import collect_claude as collect
    elif index == 2:
        from collab_local import collect_hermes as collect
    elif index == T3:
        from collab_remote import collect
    else:
        raise ValueError('Unknown collaboration source')
    return collect(home, now)


@dataclass(frozen=True)
class _Row:
    state: int
    kind: int = 0
    counts: tuple[int, ...] = (0, 0, 0, 0)
    age: int = 0
    digest: bytes = b''
    connections: tuple[int, int, int] = (0, 0, 0)
    waiting_event: int = 0


def _priority(task):
    updated, state, kind = task
    # Waiting first, then running, otherwise the latest terminal task.
    return state == STATES['waiting'], state == STATES['running'], updated, state == STATES['failed'], kind


def _summarize(records, stamp, index=0):
    connections = (0, 0, 0)
    if index == T3:
        records, total, online, local = records
        connections = total, online, local
        if (not all(type(n) is int for n in connections)
                or not 0 <= online <= total <= 255 or local not in (0, 1)):
            raise ValueError('Invalid T3 availability')
        if not (local or online):
            return _Row(0, connections=connections)
    if not isinstance(records, list):
        raise ValueError('Invalid collaboration source')
    now = int(stamp.timestamp())
    midnight = int(stamp.replace(hour=0, minute=0, second=0, microsecond=0).timestamp())
    latest = {}
    for key, status, updated, kind in records:
        if not isinstance(key, str) or not key or type(updated) is not int or not 0 < updated <= now:
            raise ValueError('Invalid collaboration record')
        state = STATES[status]
        # Each adapter determines liveness. A waiting task may span midnight.
        if status in ('failed', 'done') and updated < midnight:
            continue
        task = updated, state, KINDS[kind]
        if key not in latest or task > latest[key]:
            latest[key] = task
    if not latest:
        return _Row(1, connections=connections)

    counts = [0] * 4
    digest = hashlib.blake2s(person=b'AIC2')
    waiting = hashlib.blake2s(digest_size=4, person=b'AIC2wait')
    for key, (_, state, kind) in sorted(latest.items()):
        counts[state - 2] += 1
        # Stable across heartbeats, file enumeration order and changes in age.
        raw = key.encode()
        digest.update(struct.pack('<IBB', len(raw), state, kind))
        digest.update(raw)
        if state == STATES['waiting']:
            # Only the pending identity set drives a per-source reminder.
            waiting.update(struct.pack('<I', len(raw)))
            waiting.update(raw)
    updated, state, kind = max(latest.values(), key=_priority)
    waiting_event = (int.from_bytes(waiting.digest(), 'little') or 1) if counts[1] else 0
    return _Row(state, kind, tuple(counts), min(65535, (now - updated) // 60),
                digest.digest(), connections, waiting_event)


def _brief(rows):
    total, online, local = rows[T3].connections
    if total:
        remote = ('T3' if local else 'T3本机未接入，') + f'远端{total}台，已同步{online}台。'
    else:
        remote = 'T3仅本机可用，未接入远端。' if local else 'T3暂不可用，远端状态未知。'
    if not any(row.state for row in rows):
        return '暂时无法读取四个来源的协作状态。' + remote

    running, waiting, failed, done = map(sum, zip(*(row.counts for row in rows)))
    progress = f'{running}项进行中。' if running else ''
    outcomes = []
    if failed:
        outcomes.append(f'失败{failed}项')
    if done:
        outcomes.append(f'完成{done}项')
    today = '今天' + '，'.join(outcomes) + '。' if outcomes else ''
    if not (waiting or progress or today):
        return '已接入的助手今天暂无任务记录。' + remote + _missing(rows, NAMES)

    # Preserve the actionable sources and coverage before dropping any detail.
    for names in (NAMES, ('Codex', 'Claude', 'Hermes', 'T3')):
        pending = '、'.join(name for name, row in zip(names, rows) if row.counts[1])
        first = f'先看{pending}，共{waiting}项待处理。' if pending else ''
        core = first + remote + _missing(rows, names)
        if len(core + progress + today) <= 82:
            return core + progress + today
    if len(core + progress) <= 82:
        core += progress
    if failed and len(core + f'今天失败{failed}项。') <= 82:
        core += f'今天失败{failed}项。'
    return core


def _missing(rows, names):
    missing = '、'.join(names[i] for i in range(T3) if not rows[i].state)
    return missing + '暂不可用。' if missing else ''


def _encode(rows, stamp):
    digest = hashlib.blake2s(digest_size=4, person=b'AIC2')
    body = bytearray()
    for index, row in enumerate(rows):
        if row.digest:
            digest.update(bytes([index]) + row.digest)
        body += ROW.pack(row.state, row.kind, *(min(999, n) for n in row.counts), row.age,
                         *row.connections, row.waiting_event)
    event = 0
    if any(row.digest for row in rows):
        event = int.from_bytes(digest.digest(), 'little') or 1
    header = HEADER.pack(b'AIC2', stamp.hour, stamp.minute, event)
    return header + body, _brief(rows)


def _start(index, home, stamp):
    # A blocked file read cannot be cancelled. Keep one daemon per busy source
    # so a permission prompt cannot exhaust the executor or hold up shutdown.
    loop = asyncio.get_running_loop()
    result = loop.create_future()

    def deliver(row):
        if not result.done():
            result.set_result(row)

    def read():
        try:
            row = _summarize(_collect(index, home, int(stamp.timestamp())), stamp, index)
        except Exception:
            # Never log identifiers, exception messages or local paths.
            row = _Row(0)
        try:
            loop.call_soon_threadsafe(deliver, row)
        except RuntimeError:
            pass  # Event loop closed before a late read completed.

    try:
        threading.Thread(target=read, daemon=True).start()
    except RuntimeError:
        deliver(_Row(0))
    return result


class TeamCache:
    """One refresh per event loop, shared between the display and voice."""
    def __init__(self, home: Path | None = None):
        self.home = Path.home() if home is None else home
        self._workers = {}
        self._ttl = FRESH_SECONDS
        self._refreshing = self._stamp = self._value = None
        self._closed = False

    async def _refresh(self, stamp):
        if self._closed:
            return
        jobs = {}
        for index in range(len(NAMES)):
            old = self._workers.get(index)
            if old is None or old.done():
                jobs[index] = self._workers[index] = _start(index, self.home, stamp)
        # A late result belongs to its original sample only. Never relabel it
        # with a new time or merge it into the next day's completed counts.
        rows = [_Row(0)] * len(NAMES)
        if jobs:
            done, _ = await asyncio.wait(jobs.values(), timeout=READ_SECONDS)
            if self._closed:
                return
            for index, job in jobs.items():
                if job in done:
                    rows[index] = job.result()
        total, online, _ = rows[T3].connections
        self._ttl = 6 if online < total else FRESH_SECONDS
        self._value = _encode(rows, stamp)
        self._stamp = stamp

    async def _snapshot(self):
        # Retry once if collection straddled Shanghai midnight or a clock jump.
        for attempt in range(3):
            now = _now()
            if self._closed:
                break
            if (self._stamp and now.date() == self._stamp.date()
                    and 0 <= (now - self._stamp).total_seconds() < self._ttl):
                return self._value
            if attempt == 2:
                break
            if not self._refreshing or self._refreshing.done():
                self._refreshing = asyncio.create_task(self._refresh(now))
            await asyncio.shield(self._refreshing)
        return _encode([_Row(0)] * len(NAMES), now)

    async def get(self) -> tuple[int, bytes]:
        frame, _ = await self._snapshot()
        return 200, frame

    async def brief(self) -> str:
        _, text = await self._snapshot()
        return text

    async def close(self):
        self._closed = True
        for job in self._workers.values():
            job.cancel()
        self._workers.clear()
        if self._refreshing:
            await asyncio.shield(self._refreshing)
        self._value = self._stamp = self._refreshing = None
