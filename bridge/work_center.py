"""Bounded, session-gated Jesnieco inbox and quota snapshots. No agent writes."""
import asyncio
from dataclasses import dataclass
from datetime import datetime
from functools import partial
import hashlib
import os
from pathlib import Path
import struct
import tempfile
import threading
from zoneinfo import ZoneInfo

import collab_codex
import collab_local
import collab_remote
import quota_sources

SHANGHAI = ZoneInfo("Asia/Shanghai")
NAMES = ('Codex', 'Grok Bot', 'Hermes', 'T3 Code', 'Gemini', 'Muse', 'DeepSeek', 'Antigravity')
ADAPTERS = {0: collab_codex, 2: collab_local, 3: collab_remote}
QUOTAS = ('Codex', 'Gemini', 'Grok', 'DeepSeek')
TYPES = {'approval': 1, 'waiting': 2, 'interrupted': 3, 'failed': 4, 'done': 5, 'unread': 5, 'running': 7}
KINDS = {'chat': 1, 'automation': 2, 'job': 3, 'board': 4, 'code': 5}
HEADER = struct.Struct('<4sBBBBI')
ROW = struct.Struct('<BB5HBBBBI4H')
ITEM = struct.Struct('<QBBH64s')
QUOTA = struct.Struct('<BBBBI16s20s')
MAX_ITEMS = 24
FRAME_SIZE = HEADER.size + len(NAMES)*ROW.size + MAX_ITEMS*ITEM.size + 8*QUOTA.size
assert FRAME_SIZE == 2412
TIMEOUT = 4.5


def _now():
    return datetime.now(SHANGHAI)


def _text(value, limit):
    return value.encode('utf-8')[:limit].decode('utf-8', 'ignore').encode('utf-8')


def _id(raw, size):
    return int.from_bytes(hashlib.blake2s(raw, digest_size=size, person=b'AIC3').digest(), 'little') or 1


@dataclass(frozen=True)
class Task:
    identity: int
    source: int
    category: int
    kind: int
    updated: int
    title: str


@dataclass(frozen=True)
class Source:
    present: bool = False
    tasks: tuple | None = None
    links: tuple = (0, 0, 0)


def _tasks(index, records, now):
    # Each adapter supplies the latest meaningful state. A native read receipt
    # supersedes our fallback; no receipt does not imply that the task is unread.
    latest = {}
    for key, status, updated, kind, title, unread in records:
        if (not isinstance(key, str) or not key or type(updated) is not int or
                not 0 < updated <= now or (unread is not None and type(unread) is not bool)):
            raise ValueError('Invalid task metadata')
        category = TYPES[status]
        if status == 'done' and unread is None:
            category = 6
        # Updated times can be heartbeats on live tasks. Completion times
        # distinguish successive results of the same scheduled task.
        key_bytes = bytes((index, category)) + key.encode()
        # T3 already supplies a per-run key. Its remote timestamp can change
        # after completion, e.g. when a user edits a thread name.
        if index != 3 and 3 <= category <= 6:
            key_bytes += struct.pack('<Q', updated)
        task = Task(_id(key_bytes, 8), index, category, KINDS[kind], updated,
                    collab_local.safe_title(title))
        if key not in latest or latest[key][0].updated < updated:
            latest[key] = task, unread
    return tuple(t for t, read_flag in latest.values() if t.category != 5 or read_flag)


def _collect(index, home, now):
    adapter = ADAPTERS.get(index)
    if adapter:
        if not adapter.present(home):
            return Source()
        read = adapter.collect_center
    else:
        import collab_apps
        if not collab_apps.present(NAMES[index], home):
            return Source()
        read = partial(collab_apps.collect_center, NAMES[index])
    try:
        records = read(home, now)
        links = (0, 0, 0)
        if index == 3:
            records, total, online, local = records
            if not (0 <= online <= total <= 255 and local in (0, 1)):
                raise ValueError('Invalid T3 coverage')
            links = (total, online, local)
            if not (online or local):
                return Source(True, None, links)
        return Source(True, _tasks(index, records, now), links)
    except Exception:
        return Source(True)


def _processes():
    import collab_apps
    return collab_apps.running_apps()


def _priority(task):
    return task.category, -task.updated, task.identity


def _age(task, now):
    return min(65535, max(0, (now - task.updated) // 60))


def _row(index, source, tasks, processes, now):
    flags = int(source.present)
    if source.present and processes is not None and index not in ADAPTERS:
        flags |= 4 | (2 if NAMES[index] in processes else 0)
    n = [0] * 8
    for t in tasks:
        n[t.category] += 1
    lead = min(tasks, key=_priority, default=None)
    state = (0 if source.tasks is None else 1 if not lead else
             (0, 3, 3, 4, 4, 5, 5, 2)[lead.category])
    pending = sorted(t.identity for t in tasks if t.category <= 2)
    waiting = _id(b''.join(struct.pack('<Q', k) for k in pending), 4) if pending else 0
    counts = (n[7], n[1]+n[2], n[3]+n[4], n[5])
    return ROW.pack(state, lead.kind if lead else 0, *(min(i,999) for i in counts),
                    _age(lead, now) if lead else 0, *source.links, flags, waiting,
                    min(n[1],999), min(n[3],999), min(n[6],999), 0)


def _quota(q, now):
    def percent(x):
        if x is None:
            return 255
        # Never display a positive fractional balance as exhausted.
        return max(int(x > 0), min(100 if x == 100 else 99, int(x + .5)))
    minutes = 0xffffffff if not q.reset_at else max(0, (q.reset_at - now + 59) // 60)
    return QUOTA.pack(1 + QUOTAS.index(q.provider), percent(q.remaining), percent(q.threshold),
                      int(q.stale), minutes, _text(q.label, 16), _text(q.amount, 20))


def _select(tasks):
    # Keep at least one actionable item per source/category where possible;
    # the header counts always cover all items, including those not in the list.
    buckets = {}
    for t in sorted(tasks, key=_priority):
        group = 0 if t.category <= 4 else 1 if t.category <= 6 else 2
        buckets.setdefault((group, t.source), []).append(t)
    result = []
    while buckets and len(result) < MAX_ITEMS:
        for key in sorted(buckets):
            result.append(buckets[key].pop(0))
            if not buckets[key]:
                del buckets[key]
            if len(result) == MAX_ITEMS:
                break
    return sorted(result, key=_priority)


def encode(sources, processes, quotas, seen, stamp):
    now = int(stamp.timestamp())
    rows, tasks = [], []
    for i, src in enumerate(sources):
        active = [t for t in src.tasks or () if t.category != 6 or t.identity not in seen]
        rows.append(_row(i, src, active, processes, now))
        tasks.extend(active)
    digest = b''.join(struct.pack('<Q', k) for k in sorted(t.identity for t in tasks))
    selected = _select(tasks)
    quotas = quotas[:8]
    body = HEADER.pack(b'AIC3', stamp.hour, stamp.minute, len(selected), len(quotas),
                       _id(digest, 4) if digest else 0) + b''.join(rows)
    body += b''.join(ITEM.pack(t.identity, t.source, t.category, _age(t,now), _text(t.title,64))
                     for t in selected).ljust(ITEM.size * MAX_ITEMS, b'\0')
    body += b''.join(_quota(q,now) for q in quotas).ljust(QUOTA.size * 8, b'\0')
    return body, {t.identity for t in selected if t.category == 6}


def _start(fn):
    loop = asyncio.get_running_loop()
    future = loop.create_future()

    def deliver(value):
        if not future.done():
            future.set_result(value)

    def run():
        try:
            value = fn()
        except Exception:
            value = None
        try:
            loop.call_soon_threadsafe(deliver, value)
        except RuntimeError:
            pass
    threading.Thread(target=run, daemon=True).start()
    return future


class CenterCache:
    """Only opaque fallback receipt IDs survive a service restart, for one day."""
    def __init__(self, state, home=None):
        self.home = Path.home() if home is None else home
        self.file = Path(state) / 'jesnieco-seen.bin'
        self.workers = {}
        self.lock = asyncio.Lock()
        self.stamp = self.day = self.sample = None
        self.seen = set()
        self.offered = set()

    def _roll(self, stamp):
        today = stamp.date().toordinal()
        if self.day == today:
            return
        self.day = today
        self.seen.clear()
        self.offered.clear()
        self.stamp = self.sample = None
        try:
            if self.file.is_symlink() or not self.file.is_file() or self.file.stat().st_size > 32772:
                return
            data = self.file.read_bytes()
            if data[:4] == struct.pack('<I', today) and len(data) % 8 == 4:
                self.seen = {k for k, in struct.iter_unpack('<Q', data[4:])}
        except OSError:
            pass

    def _read(self, identity):
        if identity not in self.offered or identity in self.seen:
            return
        if len(self.seen) >= 4096:
            self.seen.pop()
        self.seen.add(identity)
        data = struct.pack('<I', self.day) + b''.join(struct.pack('<Q', k) for k in self.seen)
        try:
            with tempfile.NamedTemporaryFile(dir=self.file.parent, delete=False) as f:
                f.write(data)
            os.replace(f.name, self.file)
        except OSError:
            pass  # A read-only state directory still permits in-memory receipts.

    async def _refresh(self, stamp):
        now = int(stamp.timestamp())
        calls = [partial(_collect, i, self.home, now) for i in range(len(NAMES))]
        calls.extend((_processes, partial(quota_sources.collect, self.home, now)))
        jobs = {}
        for i, fn in enumerate(calls):
            prev = self.workers.get(i)
            if prev is None or prev.done():
                jobs[i] = self.workers[i] = _start(fn)
        if jobs:
            await asyncio.wait(jobs.values(), timeout=TIMEOUT)
        values = [jobs[i].result() if i in jobs and jobs[i].done() and not jobs[i].cancelled()
                  else None for i in range(len(calls))]
        previous = self.sample[0] if self.sample else [Source()] * len(NAMES)
        sources = [src or Source(previous[i].present) for i, src in enumerate(values[:-2])]
        self.sample = sources, values[-2], values[-1] or []
        self.stamp = stamp

    async def get(self, ack, valid):
        async with self.lock:
            stamp = _now()
            self._roll(stamp)
            if not valid():
                return 401, b''
            if ack:
                self._read(ack)
            # A cold T3 read is asynchronous. Let the firmware's one-off
            # 7.5 s retry see the newly populated remote cache.
            t3 = self.sample[0][3].links if self.sample else (0, 0, 0)
            ttl = 6 if t3[1] < t3[0] else 10
            if not self.sample or not 0 <= (stamp-self.stamp).total_seconds() < ttl:
                await self._refresh(stamp)
            if not valid():
                return 401, b''
            if _now().date() != stamp.date():
                return 202, b''
            body, offered = encode(*self.sample, self.seen, stamp)
            self.offered = (self.offered | offered) if len(self.offered) < 256 else offered
            return 200, body

    async def close(self):
        for future in self.workers.values():
            future.cancel()
        self.sample = None
        self.offered.clear()
