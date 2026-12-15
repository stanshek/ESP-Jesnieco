"""T3 linked environments, through the local T3 server's read-only MCP client.

Only explicit peer links are eligible. Never open the desktop credential store,
connect to a catalog URL, or put a token, title, path or error in a snapshot.
"""
from contextlib import closing
import http.client
import json
import os
from pathlib import Path
import sqlite3
import stat
import subprocess
import threading
import time

import collab_t3

CLI = '/opt/homebrew/bin/t3'
REFRESH = 24
MAX_AGE = 65
MAX_BODY = 2 * 1024 * 1024
MAX_PAGES = 10
FIELDS = ('threadId', 'status', 'latestRunId', 'updatedAt', 'relationshipToParent',
          'parentThreadId', 'settled', 'snoozed', 'waitingForInput',
          'blockedOnThreadWait', 'readOnly')


def _peers(home):
    with closing(sqlite3.connect(collab_t3._uri(home), uri=True, timeout=.05)) as db:
        db.execute('PRAGMA query_only=ON')
        db.execute('PRAGMA trusted_schema=OFF')
        # Include link time in the cache key so relinking invalidates old data.
        pairs = db.execute('SELECT environment_id, linked_at FROM peer_environment_links '
                           'ORDER BY environment_id LIMIT 256').fetchall()
    if len(pairs) > 255 or any(not isinstance(x, str) or not 0 < len(x) <= 256
                               for pair in pairs for x in pair):
        raise ValueError('Invalid T3 peer metadata')
    return tuple(pairs)


def _endpoint(home):
    path = home / '.t3/userdata/server-runtime.json'
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
            or info.st_mode & 0o022 or info.st_size > 65536):
        raise OSError('Untrusted T3 runtime')
    runtime = json.loads(path.read_bytes())
    port = runtime['port']
    if (type(port) is not int or not 1 <= port <= 65535
            or runtime['origin'] != f'http://127.0.0.1:{port}'):
        raise ValueError('Local T3 required')
    return port, runtime['pid'], runtime['startedAt']


def _issue(home):
    if home != Path.home():
        raise ValueError('Local user required')
    # Scope replaces the broad CLI defaults. No token in arguments or files.
    result = subprocess.run([CLI, 'auth', 'session', 'issue', '--base-dir', str(home / '.t3'),
                             '--subject', 'mcp-client', '--scope', 'orchestration:read',
                             '--label', 'Jesnieco read-only', '--ttl', '15m', '--token-only'],
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, check=True, timeout=5)
    token = result.stdout.decode('ascii').strip()
    if not 16 <= len(token) <= 8192 or not token.isprintable() or ' ' in token:
        raise ValueError('Invalid read session')
    return token


class _Reader:
    def __init__(self, port, token):
        self.port = port
        self.headers = {'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json',
                        'Accept': 'application/json, text/event-stream'}
        self.sequence = 0
        self.until = time.monotonic() + 18

    def _call(self, method, params):
        notify = method == 'notifications/initialized'
        request = {'jsonrpc': '2.0', 'method': method, 'params': params}
        self.sequence += 1
        if not notify:
            request['id'] = self.sequence
        remaining = self.until - time.monotonic()
        if remaining <= 0:
            raise TimeoutError
        # Direct IPv4 loopback only. No proxies, redirects or external hosts.
        with closing(http.client.HTTPConnection('127.0.0.1', self.port, timeout=min(10, remaining))) as conn:
            conn.request('POST', '/mcp', json.dumps(request), self.headers)
            response = conn.getresponse()
            if notify and response.status in (200, 202, 204):
                return
            if response.status != 200:
                raise OSError('T3 unavailable')
            if method == 'initialize':
                sid = response.getheader('Mcp-Session-Id')
                if sid:
                    self.headers['Mcp-Session-Id'] = sid
            body = response.read(MAX_BODY + 1)
            if len(body) > MAX_BODY:
                raise ValueError('Oversize T3 response')
            packet = json.loads(body)
            if packet.get('id') != self.sequence or 'error' in packet:
                raise ValueError('T3 RPC failed')
            return packet['result']

    def fetch(self, peer, *, center=False):
        info = self._call('initialize', {'protocolVersion': '2025-06-18', 'capabilities': {},
                                        'clientInfo': {'name': 'Jesnieco', 'version': '1.9.0'}})
        self.headers['MCP-Protocol-Version'] = info['protocolVersion']
        self._call('notifications/initialized', {})
        cursor, records = 0, []
        for _ in range(MAX_PAGES):
            args = {'environmentId': peer, 'allProjects': True, 'includeSubagents': False,
                    'limit': 100, 'cursor': cursor}
            result = self._call('tools/call', {'name': 't3_thread_list', 'arguments': args})
            if result.get('isError'):
                raise OSError('T3 peer unavailable')
            page = result.get('structuredContent')
            if page is None:
                page = json.loads(result['content'][0]['text'])
            # T3 includes titles and links on the wire. Discard on each page.
            threads = page['threads']
            if not isinstance(threads, list) or len(threads) > 100:
                raise ValueError('Invalid T3 thread list')
            for thread in threads:
                if not isinstance(thread, dict):
                    raise ValueError('Invalid T3 thread')
                metadata = {name: thread[name] for name in FIELDS if name in thread}
                if thread.get('delegatedFrom') is not None:
                    metadata['delegatedFrom'] = True
                records.append(metadata)
            following = page['nextCursor']
            if following is None:
                return collab_t3.remote_rows(peer, records, int(time.time()), center=center)
            if type(following) is not int or following <= cursor or not threads:
                raise ValueError('Invalid T3 cursor')
            cursor = following
        raise ValueError('Incomplete T3 list')


class _Pool:
    """Refresh on demand. A slow peer never holds up the device or other peers."""
    def __init__(self):
        self.lock = threading.Lock()
        self.auth_lock = threading.Lock()
        self.token = self.endpoint = None
        self.expires = 0
        self.entries = {}
        self.pending = set()

    def _read(self, home, key):
        rows = None
        try:
            endpoint, peer, _ = key
            with self.auth_lock:
                if self.endpoint != endpoint or time.monotonic() >= self.expires:
                    self.token = _issue(home)
                    self.endpoint = endpoint
                    self.expires = time.monotonic() + 14 * 60
                token = self.token
            if _endpoint(home) != endpoint:
                raise OSError('T3 restarted')
            rows = _Reader(endpoint[0], token).fetch(peer, center=True)
        except Exception:
            # No error bodies or server data in logs. A failed source is unknown.
            pass
        finally:
            with self.lock:
                self.pending.discard(key)
                if key in self.entries:
                    self.entries[key] = (time.monotonic(), time.time(), rows)

    def sample(self, home, peers, now, *, center=False):
        try:
            endpoint = _endpoint(home) if peers else None
        except (OSError, ValueError, KeyError, TypeError):
            endpoint = None
        keys = [(endpoint, *peer) for peer in peers] if endpoint else []
        # The local link query is sorted. A slow/offline peer must not renumber
        # the remaining sources. Never show a peer ID, remote name or prompt.
        positions = {key: i for i, key in enumerate(keys, 1)}
        records, online = [], 0
        clock = time.monotonic()
        with self.lock:
            self.entries = {key: self.entries.get(key) for key in keys}
            # Oldest attempts first. Cap concurrent requests even on a large catalog.
            for key in sorted(keys, key=lambda k: (self.entries[k] or (0,))[0]):
                entry = self.entries[key]
                due = not entry or clock - entry[0] >= REFRESH
                if due and key not in self.pending and len(self.pending) < 4:
                    self.pending.add(key)
                    try:
                        threading.Thread(target=self._read, args=(home, key), daemon=True).start()
                    except RuntimeError:
                        self.pending.discard(key)
                if not entry or not (0 <= clock - entry[0] <= MAX_AGE and 0 <= now - int(entry[1]) <= MAX_AGE):
                    continue
                if entry[2] is not None:
                    online += 1
                    if center:
                        for event, state, stamp, kind, _, receipt in entry[2]:
                            label = f'远端 {positions[key]} · {event[:4].upper()}'
                            records.append((event, state, stamp, kind, label, receipt))
                    else:
                        records.extend(row[:4] for row in entry[2] if row[1] != 'interrupted')
        return records, online


_pool = _Pool()


def _collect(home, now, *, center):
    try:
        local = (collab_t3.collect_center if center else collab_t3.collect)(home, now)
        ready = 1
    except (OSError, ValueError, TypeError):
        local, ready = [], 0
    try:
        peers = _peers(home)
    except (OSError, sqlite3.Error, ValueError):
        return local, 0, 0, ready
    rows, online = _pool.sample(home, peers, now, center=center)
    return local + rows, len(peers), online, ready


def present(home):
    return collab_t3.present(home)


def collect(home, now):
    return _collect(home, now, center=False)


def collect_center(home, now):
    return _collect(home, now, center=True)
