"""Read Token Monitor sync-v1 subscription snapshots, independently of token counts.

No network calls. The caller runs this bounded reader off the asyncio loop, since
opening even a small iCloud file can block. Only public display names and numbers
leave this module. A missing quota is never an exhausted quota.
"""
from dataclasses import dataclass
from pathlib import Path
import socket

import token_usage as sync


@dataclass(frozen=True)
class Quota:
    provider: str
    label: str
    remaining: float | None
    threshold: float | None
    reset_at: int | None
    amount: str = ''
    stale: bool = False


@dataclass(frozen=True)
class _Sample:
    local: bool
    account: str
    at: float
    stale: bool
    item: dict


_NAMES = {'codex': 'Codex', 'antigravity': 'Gemini', 'grok': 'Grok', 'deepseek': 'DeepSeek'}
_WINDOWS = {300: '5h', 1440: '日', 10080: '周', 43200: '30天'}
_ROOT = Path('Library/Mobile Documents/com~apple~CloudDocs/Token Monitor/sync-v1')


def _number(value, upper=100):
    # Also rejects bool, NaN, infinite and out-of-range numbers.
    return type(value) in (int, float) and 0 <= value <= upper


def _machine(value):
    return value.split('.', 1)[0].casefold() if isinstance(value, str) else ''


def _candidates(root, now):
    # Share the dashboard's path, identity, file size and retirement checks.
    reader = sync.SyncReader(root)
    reader._deletions()
    local = _machine(socket.gethostname())
    for digest, path in sync._documents(root / 'devices', 'device').items():
        try:
            doc = sync._document(path, digest, 'device', 'deviceId')
            if sync._revision(doc['revision']) <= reader.removed.get(digest, -1):
                continue
            record = sync._object(doc['record'])
            if record['deviceId'] != doc['deviceId']:
                continue
            limits = sync._object(record['limits'])
            providers = limits['providers']
            if not isinstance(providers, list) or len(providers) > 128:
                continue
            interval = limits.get('refreshMs')
            # Two refresh periods, bounded between ten and thirty minutes.
            ttl = max(600, min(2 * interval // 1000, 1800)) if type(interval) is int else 600
            here = bool(local and _machine(record.get('hostname')) == local)
        except sync.INVALID:
            continue
        for item in providers:
            try:
                provider = sync._object(item)['provider']
                if provider not in _NAMES or item.get('status') != 'ok':
                    continue
                # The limits poll has its own clock, independent of usage sync.
                at = sync._time(item['updatedAt']).timestamp()
                if not -300 <= now - at < 86400:
                    continue
                account = item.get('accountKey')
                identity = sync._identifier(account) if account else digest
                yield provider, _Sample(here, identity, at, now - at > ttl, item)
            except sync.INVALID:
                continue


def _money(provider, stale):
    balance = provider.get('balance')
    if not isinstance(balance, dict):
        windows = provider.get('windows')
        if not isinstance(windows, list):
            return []
        credits = [w for w in windows if isinstance(w, dict) and w.get('metric') == 'credits']
        if len(credits) != 1:
            return []
        balance = credits[0]
        value = balance.get('remaining')
    else:
        value = balance.get('amount')
    prefix = {'CNY': '¥', 'USD': '$'}.get(balance.get('currency'))
    if not prefix or not _number(value, 999999999):
        return []
    return [Quota('DeepSeek', '余额', None, None, None, f'{prefix}{value:.2f}', stale)]


def _window(provider, w, now, stale):
    if (w.get('metric') == 'credits' or w.get('showMeter') is False
            or w.get('productId') not in (None, '', provider)):
        return None
    # Antigravity also publishes Claude/GPT windows with the same durations.
    if provider == 'antigravity' and not str(w.get('label', '')).lower().startswith('gemini '):
        return None
    if provider == 'codex' and (w.get('additional') or w.get('limitId') not in (None, '', 'codex')):
        return None
    minutes = w.get('windowMinutes')
    if not _number(minutes, 525600) or minutes not in _WINDOWS:
        return None
    remaining, used = w.get('remainingPercent'), w.get('usedPercent')
    if remaining is None and _number(used):
        remaining = 100 - used
    if not _number(remaining):
        return None
    reset = threshold = None
    if w.get('resetsAt'):
        end = int(sync._time(w['resetsAt']).timestamp())
        if end <= now:  # Need the next real sample; never assume a refill.
            return None
        if w.get('boundaryKind') in (None, '', 'reset'):
            reset = end
            # Token Monitor's pace line compares remaining quota to remaining
            # time in this specific window, not time left before midnight.
            if not stale and end - now <= minutes * 60:
                threshold = 100 * (end - now) / (minutes * 60)
    return Quota(_NAMES[provider], _WINDOWS[minutes], float(remaining), threshold, reset, stale=stale)


def _rows(provider, candidates, now):
    if not candidates:
        return []
    # Different machines can be signed into different accounts. Prefer this
    # Mac's account, allowing a fresher observation of that same account.
    accounts = {v.account for v in candidates if v.local}
    if not accounts:
        accounts = {v.account for v in candidates}
    if len(accounts) != 1:
        return []
    selected = max((v for v in candidates if v.account in accounts), key=lambda v: (v.at, v.local))
    if provider == 'deepseek':
        return _money(selected.item, selected.stale)
    windows = selected.item.get('windows')
    if not isinstance(windows, list) or len(windows) > 128:
        return []
    rows = {}
    for w in windows:
        try:
            row = _window(provider, sync._object(w), now, selected.stale)
        except sync.INVALID:
            continue
        if row:
            rows[row.label] = row
    return [rows[label] for label in _WINDOWS.values() if label in rows][:2]


def collect(home: Path, now: int) -> list[Quota]:
    """Return up to two windows per subscription plus DeepSeek's wallet."""
    sources = {name: [] for name in _NAMES}
    try:
        for provider, candidate in _candidates(Path(home) / _ROOT, now):
            sources[provider].append(candidate)
    except sync.INVALID:
        # Permission denied or unreadable deletion ledger: no reliable feed.
        pass
    result = []
    for provider, candidates in sources.items():
        try:
            rows = _rows(provider, candidates, now)
        except sync.INVALID:
            rows = []
        label = '余额' if provider == 'deepseek' else ''
        result.extend(rows or [Quota(_NAMES[provider], label, None, None, None)])
    return result
