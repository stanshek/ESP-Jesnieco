"""Synthetic T3 peer links and scripted MCP responses. No server, CLI or user data."""
from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import collab_remote as remote


NOW = 1797210000
PORT = 24567
SESSION = 'synthetic-PRIVATE-session'
PEER = 'PRIVATE-peer'
LINKS = ((PEER, 'first'),)


def item(age=12, **fields):
    return dict({'threadId': 'PRIVATE-thread', 'latestRunId': 'PRIVATE-run', 'status': 'running',
                 'updatedAt': datetime.fromtimestamp(NOW-age, timezone.utc).isoformat(),
                 'settled': False, 'snoozed': False, 'title': 'PRIVATE title',
                 'link': 'PRIVATE link', 'prompt': 'PRIVATE prompt', 'path': 'PRIVATE path'}, **fields)


def response(sequence, result=None, *, status=200):
    reply = Mock(status=status)
    reply.getheader.return_value = 'synthetic-session-id'
    reply.read.return_value = json.dumps({'id': sequence, 'result': result}).encode()
    return reply


def page(*items, following=None):
    return {'structuredContent': {'threads': list(items), 'nextCursor': following}}


class RemoteTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, 'home', return_value=self.home))
        self.cli = self.enterContext(patch.object(remote.subprocess, 'run'))
        self.cli.return_value.stdout = (SESSION + '\n').encode()
        self.http = self.enterContext(patch.object(remote.http.client, 'HTTPConnection'))
        self.conn = self.http.return_value
        self.tick = 100
        self.now = NOW
        self.enterContext(patch.object(remote, 'time', SimpleNamespace(
            time=lambda: self.now, monotonic=lambda: self.tick)))
        self.runtime = self.home / '.t3/userdata/server-runtime.json'
        self.runtime.parent.mkdir(parents=True)
        self.configure()
        self.pool = remote._Pool()
        self.enterContext(patch.object(remote, '_pool', self.pool))
        # Queue workers until explicitly released, for deterministic races.
        self.work = []
        def worker(*, target, args, daemon):
            return SimpleNamespace(start=lambda: self.work.append(lambda: target(*args)))
        self.enterContext(patch.object(remote, 'threading', SimpleNamespace(Thread=worker)))

    def configure(self, **overrides):
        self.runtime.write_text(json.dumps(dict({'port': PORT, 'origin': f'http://127.0.0.1:{PORT}',
                                                 'pid': 2, 'startedAt': 'start'}, **overrides)))
        self.runtime.chmod(0o600)

    def serve(self, *pages):
        self.conn.getresponse.side_effect = [
            response(1, {'protocolVersion': '2025-06-18'}), response(None, status=202),
            *(response(i, page_result) for i, page_result in enumerate(pages, 3))]

    def sample(self, peers=LINKS):
        return self.pool.sample(self.home, peers, self.now)

    def finish(self):
        while self.work:
            self.work.pop(0)()

    def test_issue_only_local_short_lived_read_scope(self):
        with self.assertRaises(ValueError):
            remote._issue(self.home / 'other')
        self.cli.assert_not_called()
        self.assertEqual(remote._issue(self.home), SESSION)
        args, options = self.cli.call_args
        command, = args
        self.assertEqual(command[:4], [remote.CLI, 'auth', 'session', 'issue'])
        self.assertEqual(command.count('--scope'), 1)
        for flag, value in [('--scope', 'orchestration:read'), ('--subject', 'mcp-client'),
                            ('--ttl', '15m'), ('--base-dir', str(self.home / '.t3'))]:
            self.assertEqual(command[command.index(flag) + 1], value)
        self.assertIn('--token-only', command)
        self.assertNotIn(SESSION, repr(command))
        self.assertTrue(options['check'])
        self.assertFalse(options.get('shell'))
        self.assertGreater(options['timeout'], 0)
        self.assertEqual(options['stderr'], remote.subprocess.DEVNULL)
        for invalid in (b'', b'short', b'x' * 8193, b'invalid session with spaces'):
            self.cli.return_value.stdout = invalid
            with self.assertRaises(ValueError):
                remote._issue(self.home)

    def test_reject_untrusted_runtime_without_issuing_or_connecting(self):
        for change in ({'port': 0}, {'port': 65536}, {'port': True},
                       {'origin': f'http://localhost:{PORT}'}, {'origin': 'https://outside.invalid'},
                       {'origin': f'http://127.0.0.1:{PORT}@outside.invalid'}):
            self.configure(**change)
            self.assertEqual(self.sample(), ([], 0))
        self.configure()
        self.runtime.chmod(0o666)
        self.assertEqual(self.sample(), ([], 0))
        fixture = self.runtime.with_suffix('.fixture')
        self.runtime.rename(fixture)
        fixture.chmod(0o600)
        self.runtime.symlink_to(fixture)
        self.assertEqual(self.sample(), ([], 0))
        self.assertFalse(self.work)
        self.cli.assert_not_called()
        self.http.assert_not_called()

    def test_loopback_mcp_only_discard_private_fields_and_merge_moving_pages(self):
        # A new cancelled run on page two supersedes the old pending request.
        cancelled = item(3, latestRunId='new', status='cancelled')
        running = item(1, threadId='another')
        second = {'content': [{'type': 'text', 'text': json.dumps(page(cancelled, running)['structuredContent'])}]}
        self.serve(page(item(waitingForInput=True), following=2), second)
        with patch.object(remote.collab_t3, 'remote_rows', wraps=remote.collab_t3.remote_rows) as project:
            rows = remote._Reader(PORT, SESSION).fetch(PEER)
        self.assertEqual([r[1:] for r in rows], [('running', NOW-1, 'code')])
        self.assertNotIn('PRIVATE', repr(rows))
        self.assertEqual(project.call_count, 1)
        for thread in project.call_args.args[1]:
            self.assertFalse({'title', 'link', 'prompt', 'path'} & thread.keys())
        self.assertEqual(self.http.call_count, 4)
        for args, kwargs in self.http.call_args_list:
            self.assertEqual(args, ('127.0.0.1', PORT))
            self.assertTrue(0 < kwargs['timeout'] <= 10)
        requests = []
        for args, _ in self.conn.request.call_args_list:
            method, path, body, headers = args
            self.assertEqual((method, path), ('POST', '/mcp'))
            self.assertEqual(headers['Authorization'], 'Bearer ' + SESSION)
            self.assertNotIn(SESSION, body)
            requests.append(json.loads(body))
        self.assertEqual([r['method'] for r in requests],
                         ['initialize', 'notifications/initialized', 'tools/call', 'tools/call'])
        self.assertNotIn('id', requests[1])
        for request, cursor in zip(requests[2:], [0, 2]):
            self.assertEqual(request['params'], {'name': 't3_thread_list', 'arguments': {
                'environmentId': PEER, 'includeSubagents': False, 'allProjects': True,
                'cursor': cursor, 'limit': 100}})

    def test_failed_auth_redirect_oversize_and_bad_rpc_never_return_data(self):
        for status in (401, 403, 302, 503):
            reply = response(1, status=status)
            self.conn.getresponse.return_value = reply
            with self.assertRaises(OSError):
                remote._Reader(PORT, SESSION).fetch(PEER)
            reply.read.assert_not_called()
        self.assertEqual(self.http.call_count, 4)
        for body in (b'x' * (remote.MAX_BODY + 1), b'{"id":1,"error":"PRIVATE error"}',
                     b'{"id":77,"result":{}}', b'not JSON'):
            reply = response(1)
            reply.read.return_value = body
            self.conn.getresponse.return_value = reply
            with self.assertRaises(ValueError) as error:
                remote._Reader(PORT, SESSION).fetch(PEER)
            self.assertNotIn('PRIVATE', str(error.exception))
            reply.read.assert_called_once_with(remote.MAX_BODY + 1)

    def test_incomplete_or_invalid_pages_do_not_publish_partial_rows(self):
        for bad in (page(item(), following=1), page(item(), following=True), page(following=2),
                    page(*([item()] * 101)), {'isError': True, 'content': [{'text': 'PRIVATE'}]}):
            self.serve(page(item(), following=1), bad)
            with self.assertRaises((ValueError, OSError)):
                remote._Reader(PORT, SESSION).fetch(PEER)
        self.serve(*(page(item(), following=i+1) for i in range(remote.MAX_PAGES)))
        with self.assertRaises(ValueError):
            remote._Reader(PORT, SESSION).fetch(PEER)

    def test_read_failure_is_unavailable_not_online_empty(self):
        self.cli.side_effect = OSError('PRIVATE error')
        self.assertEqual(self.sample(), ([], 0))
        self.finish()
        self.assertEqual(self.sample(), ([], 0))
        self.assertNotIn('PRIVATE error', repr(self.pool.entries))
        self.http.assert_not_called()
        self.cli.side_effect = None
        self.tick += remote.REFRESH
        self.serve(page())
        self.sample()
        self.finish()
        self.assertEqual(self.sample(), ([], 1))
        self.assertEqual(self.cli.call_count, 2)

    def test_single_flight_limit_shared_auth_and_partial_peer_failure(self):
        peers = tuple((f'p{i}', 'link') for i in range(5))
        with patch.object(remote._Reader, 'fetch', side_effect=[[], OSError(), [], [], []]) as fetch:
            for _ in range(10):
                self.assertEqual(self.sample(peers), ([], 0))
            self.assertEqual(len(self.work), 4)
            self.finish()
            self.assertEqual(self.sample(peers), ([], 3))
            self.assertEqual(len(self.work), 1)
            self.finish()
            self.assertEqual(self.sample(peers), ([], 4))
            self.assertEqual(fetch.call_count, 5)
            self.cli.assert_called_once()

    def test_center_and_legacy_share_one_fetch_but_keep_different_shapes(self):
        self.serve(page(item(status='interrupted'),item(threadId='done',status='completed'),
                        item(threadId='wait',status='waiting',waitingForInput=True)))
        self.assertEqual(self.sample(), ([],0))
        self.finish()
        rows, online = self.pool.sample(self.home,LINKS,self.now,center=True)
        self.assertEqual(online,1)
        self.assertCountEqual([r[1] for r in rows],['waiting','done','interrupted'])
        self.assertTrue(all(r[4:]==(f'远端 1 · {r[0][:4].upper()}',None) for r in rows))
        self.assertNotIn('PRIVATE', repr(rows))
        old, online = self.sample()
        self.assertEqual(online,1)
        self.assertCountEqual([r[1] for r in old],['waiting','done'])
        self.assertTrue(all(len(r)==4 for r in old))
        self.assertFalse(self.work)
        self.cli.assert_called_once()

    def test_stale_cache_disappears_during_refresh_and_after_failure(self):
        self.serve(page(item()))
        self.sample()
        self.finish()
        rows, online = self.sample()
        self.assertEqual((len(rows), online), (1, 1))
        self.assertNotIn('PRIVATE', repr(rows))
        self.now += remote.MAX_AGE + 1
        self.assertEqual(self.sample(), ([], 0))  # Wall clock advanced while suspended.
        self.now = NOW
        self.tick += remote.REFRESH
        self.assertEqual(self.sample(), (rows, 1))
        self.tick += remote.MAX_AGE
        self.assertEqual(self.sample(), ([], 0))
        self.assertEqual(len(self.work), 1)
        self.conn.getresponse.side_effect = OSError('PRIVATE')
        self.finish()
        self.assertEqual(self.sample(), ([], 0))

    def test_removed_peer_relinked_peer_and_restarted_server(self):
        self.serve(page(item()))
        self.sample()
        self.assertEqual(self.sample(()), ([], 0))
        self.finish()
        self.assertFalse(self.pool.entries)  # A late response cannot restore an unlinked peer.
        self.serve(page(item()))
        self.assertEqual(self.sample(), ([], 0))
        self.finish()
        self.assertEqual(self.sample()[1], 1)
        relinked = ((PEER, 'second'),)
        self.assertEqual(self.sample(relinked), ([], 0))
        self.configure(pid=3)
        self.finish()
        self.assertEqual(self.sample(relinked), ([], 0))
        self.serve(page())
        self.finish()
        self.assertEqual(self.sample(relinked), ([], 1))
        self.assertEqual(self.cli.call_count, 2)

    def test_only_linked_peers_and_independent_local_availability(self):
        dbpath = self.runtime.with_name('statev2.sqlite')
        with closing(sqlite3.connect(dbpath, isolation_level=None)) as db:
            db.executescript("""
                CREATE TABLE peer_environment_links(environment_id,linked_at);
                CREATE TABLE environments(environment_id,url);
                INSERT INTO environments VALUES ('not-linked','https://outside.invalid');
                INSERT INTO peer_environment_links VALUES ('a','one'), ('b','two');
            """)
        before = dbpath.read_bytes()
        local = [('local', 'done', NOW, 'code')]
        with patch.object(remote.collab_t3, 'collect', return_value=local) as read:
            self.assertEqual(remote.collect(self.home, NOW), (local, 2, 0, 1))
            with patch.object(remote._Reader, 'fetch', side_effect=[[], OSError()]) as fetch:
                self.finish()
                self.assertEqual([c.args[0] for c in fetch.call_args_list], ['a', 'b'])
            self.assertEqual(remote.collect(self.home, NOW), (local, 2, 1, 1))
            read.side_effect = OSError()
            self.assertEqual(remote.collect(self.home, NOW), ([], 2, 1, 0))
            with patch.object(remote, '_peers', side_effect=sqlite3.OperationalError()):
                self.assertEqual(remote.collect(self.home, NOW), ([], 0, 0, 0))
        self.assertEqual(dbpath.read_bytes(), before)
        self.http.assert_not_called()


if __name__ == '__main__':
    unittest.main()
