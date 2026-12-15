"""Synthetic T3 Code metadata. No real T3 files or processes."""
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import collab_t3 as t3

MIDNIGHT = int(datetime(2026, 12, 14, tzinfo=t3.SHANGHAI).timestamp())
NOW = MIDNIGHT + 120


def iso(seconds):
    if seconds is not None:
        return datetime.fromtimestamp(seconds, timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z')


class T3Tests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.path = self.home / '.t3/userdata/statev2.sqlite'
        self.path.parent.mkdir(parents=True)
        self.db = sqlite3.connect(self.path, isolation_level=None)
        self.addCleanup(self.db.close)
        self.db.executescript("""
            CREATE TABLE projection_projects(project_id PRIMARY KEY, archived_at, deleted_at);
            INSERT INTO projection_projects VALUES (1,NULL,NULL);
            CREATE TABLE orchestration_v2_projection_threads(thread_id PRIMARY KEY,
                project_id, archived_at, deleted_at, updated_at, title);
            CREATE TABLE orchestration_v2_projection_runs(thread_id, run_id PRIMARY KEY,
                ordinal, status, requested_at, completed_at);
            CREATE TABLE orchestration_v2_projection_subagents(child_thread_id);
            CREATE TABLE orchestration_v2_projection_nodes(thread_id, node_id PRIMARY KEY, run_id);
            CREATE TABLE orchestration_v2_projection_runtime_requests(thread_id, node_id,
                status, kind, created_at, resolved_at);
            CREATE TABLE orchestration_v2_projection_turn_items(thread_id, run_id, ordinal, updated_at);
        """)

    def run_row(self, key, status, start=NOW-60, end=None, ordinal=1):
        self.db.execute("INSERT OR IGNORE INTO orchestration_v2_projection_threads "
                        "(thread_id,project_id,archived_at,deleted_at,updated_at,title) VALUES "
                        "(?,1,NULL,NULL,?,'PRIVATE TITLE')", (key, iso(NOW)))
        run = f'{key}:{ordinal}'
        self.db.execute("INSERT INTO orchestration_v2_projection_runs VALUES (?,?,?,?,?,?)",
                        (key, run, ordinal, status, iso(start), iso(end)))
        self.db.execute("INSERT INTO orchestration_v2_projection_nodes VALUES (?,?,?)", (key, run, run))
        return run

    def request(self, key, run, kind, created=NOW-10, resolved=None):
        self.db.execute("INSERT INTO orchestration_v2_projection_runtime_requests VALUES (?,?,?,?,?,?)",
                        (key, run, 'pending', kind, iso(created), iso(resolved)))

    def read(self):
        with patch.object(Path, 'home', return_value=self.home):
            rows = t3.read_local(NOW)
        self.assertNotIn('PRIVATE', repr(rows))
        self.assertEqual(len(rows), len({row[0] for row in rows}))
        return [row[1:] for row in rows]

    def test_latest_status_and_shanghai_midnight(self):
        self.assertEqual(self.read(), [])
        self.run_row('PRIVATE-success', 'completed', MIDNIGHT-9999, MIDNIGHT)
        self.run_row('yesterday', 'completed', MIDNIGHT-43, MIDNIGHT-1)
        self.run_row('future', 'completed', end=NOW+1)
        self.run_row('no-end', 'completed')
        self.run_row('retry', 'failed', end=NOW-30)
        self.run_row('retry', 'cancelled', NOW-20, NOW-10, 2)
        self.run_row('fail', 'failed', end=NOW)
        self.assertEqual(self.read(), [('failed', NOW, 'code'), ('done', MIDNIGHT, 'code')])

    def test_only_open_current_requests_require_attention(self):
        kinds = ('command', 'file-read', 'file-change', 'mcp-elicitation', 'permission', 'user_input')
        for kind in kinds:
            self.request(kind, self.run_row(kind, 'waiting'), kind)
        self.request('resolved', self.run_row('resolved', 'waiting'), 'permission', resolved=NOW-1)
        self.request('other', self.run_row('other', 'waiting'), 'dynamic_tool_call')
        self.request('retry', self.run_row('retry', 'waiting'), 'user_input')
        self.run_row('retry', 'running', NOW-3, ordinal=2)
        self.request('expired', self.run_row('expired', 'waiting', NOW-100000), 'permission', NOW-99999)
        self.assertCountEqual(self.read(), [('waiting', NOW-10, 'code')]*len(kinds) + [('running', NOW-3, 'code')])

    def test_local_keys_follow_runs(self):
        self.run_row('same-thread', 'running')
        first = t3.collect(self.home, NOW)[0][0]
        self.run_row('same-thread', 'running', ordinal=2)
        self.assertNotEqual(first, t3.collect(self.home, NOW)[0][0])

    def test_only_active_runs_with_fresh_evidence(self):
        self.run_row('queued', 'queued')
        self.run_row('stale', 'running', NOW-3600)
        self.run_row('closed', 'running', end=NOW-1)
        run = self.run_row('current', 'running', NOW-3600)
        self.db.execute('INSERT INTO orchestration_v2_projection_turn_items VALUES (?,?,1,?)',
                        ('current', run, iso(NOW-3)))
        self.assertEqual(self.read(), [('running', NOW-3, 'code')])

    def test_hidden_child_and_project(self):
        for key in ('archived', 'deleted', 'child', 'active'):
            self.run_row(key, 'running')
        self.db.execute("UPDATE orchestration_v2_projection_threads SET archived_at=1 WHERE thread_id='archived'")
        self.db.execute("UPDATE orchestration_v2_projection_threads SET deleted_at=1 WHERE thread_id='deleted'")
        self.db.execute("INSERT INTO orchestration_v2_projection_subagents VALUES ('child')")
        self.assertEqual(self.read(), [('running', NOW-60, 'code')])
        self.db.execute("UPDATE projection_projects SET archived_at=1")
        self.assertEqual(self.read(), [])

    def test_live_wal_and_unsupported_schema(self):
        self.db.execute('PRAGMA journal_mode=WAL')
        self.run_row('wal', 'completed', end=NOW)
        before = set(self.path.parent.iterdir())
        self.assertEqual(self.read(), [('done', NOW, 'code')])
        self.assertEqual(set(self.path.parent.iterdir()), before)
        self.db.execute('DROP TABLE orchestration_v2_projection_runs')
        with self.assertRaises(OSError):
            self.read()

    def test_symlinks_and_missing_sources(self):
        with self.assertRaises(OSError):
            t3.collect(self.home / 'missing', NOW)
        self.db.close()
        other = self.path.with_name('fixture')
        self.path.rename(other)
        self.path.symlink_to(other)
        with self.assertRaises(OSError):
            self.read()


    def test_center_interrupted_and_requests(self):
        self.assertTrue(t3.present(self.home))
        self.assertFalse(t3.present(self.home / 'missing'))
        self.run_row('a','interrupted',end=NOW-1)
        self.run_row('b','cancelled',end=NOW-1)
        for kind in ('user_input','command','file-read','file-change','mcp-elicitation','permission'):
            run = self.run_row(kind,'waiting')
            self.request(kind,run,kind)
        rows = t3.collect_center(self.home, NOW)
        self.assertEqual(sorted(r[1] for r in rows), ['approval']*4+['interrupted']+['waiting']*2)
        self.assertTrue(all(r[4:]==('',None) for r in rows))
        self.assertEqual([r[0] for r in self.read()], ['waiting']*6)

    def test_center_visits_settle_snooze_and_title_provenance(self):
        self.db.execute('ALTER TABLE orchestration_v2_projection_threads ADD COLUMN payload_json')
        for key, stamp in [('stale',MIDNIGHT-5),('read',NOW-5),('unknown',NOW-5),
                           ('later',NOW-5),('hidden',NOW-5),('other',NOW-5)]:
            self.run_row(key,'completed',start=stamp-60,end=stamp)
            metadata = {'lastVisitedAt':iso(stamp), 'titleRenamed':False}
            if key == 'stale':
                metadata.update(lastVisitedAt=iso(stamp-.001),titleRenamed=True)
            elif key == 'unknown':
                metadata.update(lastVisitedAt=None)
            elif key == 'later':
                metadata.update(snoozedUntil=iso(NOW+3600))
            elif key == 'hidden':
                metadata.update(settledOverride='settled')
            elif key == 'other':
                metadata.update(titleRenamed=True)
            title = {'stale':'额度显示','other':'https://private.example'}.get(key,'PRIVATE PROMPT')
            self.db.execute('UPDATE orchestration_v2_projection_threads SET payload_json=?,title=? '
                            'WHERE thread_id=?',(json.dumps(metadata), title, key))
        rows = t3.collect_center(self.home, NOW)
        self.assertCountEqual([r[4:] for r in rows],
                              [('额度显示',True),('',False),('',None),('',False)])
        self.assertEqual(len(self.read()),5)


class RemoteTests(unittest.TestCase):
    def thread(self, state='running', **fields):
        return dict({'threadId': 'PRIVATE-1', 'latestRunId': 'PRIVATE-run', 'status': state,
                     'updatedAt': iso(NOW-12), 'parentThreadId': None, 'relationshipToParent': None,
                     'settled': False, 'snoozed': False, 'blockedOnThreadWait': False,
                     'title': 'PRIVATE TITLE', 'link': 'PRIVATE LINK'}, **fields)

    def rows(self, *items):
        rows = t3.remote_rows('PRIVATE-peer', list(items), NOW)
        self.assertNotIn('PRIVATE', repr(rows))
        return rows

    def test_only_pending_input_needs_attention(self):
        for status in ('waiting', 'running'):
            item = self.thread(status, waitingForInput=True)
            self.assertEqual(self.rows(item)[0][1:], ('waiting', NOW-12, 'code'))
        self.assertEqual(self.rows(self.thread('waiting', pendingBackgroundTasks=[{'awaited': True}])), [])
        self.assertEqual(self.rows(self.thread('waiting', waitingForInput=False)), [])
        self.assertEqual(self.rows(self.thread('running'))[0][1:], ('running', NOW-12, 'code'))
        self.assertEqual(self.rows(self.thread('completed'))[0][1:], ('done', NOW-12, 'code'))
        self.assertEqual(self.rows(self.thread('failed'))[0][1:], ('failed', NOW-12, 'code'))

    def test_freshness_and_exclusions(self):
        for changes in [
            {'snoozed': True}, {'settled': True}, {'blockedOnThreadWait': True}, {'readOnly': True},
            {'relationshipToParent': 'subagent', 'parentThreadId': 'parent'},
            {'delegatedFrom': {'threadId': 'PRIVATE'}}, {'updatedAt': iso(NOW-t3.WAIT_AGE-1)},
        ]:
            self.assertEqual(self.rows(self.thread('waiting', waitingForInput=True, **changes)), [])
        self.assertEqual(self.rows(self.thread('running', updatedAt=iso(NOW-t3.RUN_AGE-1))), [])
        self.assertEqual(self.rows(self.thread('failed', updatedAt=iso(MIDNIGHT-1))), [])
        self.assertEqual(self.rows(self.thread('completed', updatedAt=iso(NOW+60))), [])
        for status in ('cancelled', 'rolled_back', 'interrupted', 'preparing', 'starting', 'queued'):
            self.assertEqual(self.rows(self.thread(status)), [])
        self.assertEqual(self.rows(self.thread('idle', latestRunId=None)), [])
        self.assertEqual(len(self.rows(self.thread(parentThreadId='parent', relationshipToParent='fork'))), 1)

    def test_bad_protocol_cannot_claim_idle(self):
        self.assertEqual(self.rows(), [])
        for wrong in (None, {}, [None], [{}], [self.thread('unknown')], [self.thread('')],
                      [self.thread(updatedAt='yesterday')], [self.thread(threadId='')],
                      [self.thread(waitingForInput='false')], [self.thread(latestRunId=None)],
                      [self.thread(), self.thread(snoozed=0)]):
            with self.assertRaises(OSError):
                t3.remote_rows('peer', wrong, NOW)

    def test_peer_and_run_identity_survive_ui_updates(self):
        old = self.thread('waiting', waitingForInput=True)
        key = self.rows(old)[0][0]
        same = dict(old, updatedAt=iso(NOW), title='REDACTED')
        self.assertEqual(self.rows(old, same), [(key, 'waiting', NOW, 'code')])
        self.assertNotEqual(t3.remote_rows('other', [old], NOW)[0][0], key)
        self.assertNotEqual(self.rows(dict(old, latestRunId='new'))[0][0], key)
        self.assertEqual(self.rows(dict(same, snoozed=True), old), [])
        self.assertEqual(self.rows(old, dict(same, snoozed=True)), [])
