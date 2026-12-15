"""Synthetic local Codex metadata. No installed user data or running services."""
from contextlib import closing
from datetime import datetime
from pathlib import Path
import sqlite3
import tempfile
import unittest
from zoneinfo import ZoneInfo

import collab_codex as codex

MIDNIGHT = int(datetime(2026, 12, 14, tzinfo=ZoneInfo('Asia/Shanghai')).timestamp())
NOW = MIDNIGHT + 120


class CodexTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.home / '.codex'
        self.root.mkdir()
        self.state = self.create('state_5.sqlite', """
            CREATE TABLE threads(id TEXT PRIMARY KEY, updated_at INTEGER, archived INTEGER,
                source TEXT, thread_source TEXT, agent_path TEXT, title TEXT);
            CREATE TABLE thread_spawn_edges(child_thread_id TEXT PRIMARY KEY);
        """)
        self.history = self.create('thread_history_1.sqlite', """
            CREATE TABLE thread_turns(thread_id TEXT, turn_id TEXT, rollout_ordinal INTEGER,
                status TEXT, started_at INTEGER, completed_at INTEGER, root_turn_id TEXT);
            CREATE TABLE thread_items(thread_id TEXT, turn_id TEXT, rollout_ordinal INTEGER,
                created_at_ms INTEGER, started_at_ms INTEGER, completed_at_ms INTEGER);
        """)

    def create(self, name, schema):
        conn = self.enterContext(closing(sqlite3.connect(self.root / name, isolation_level=None)))
        conn.executescript(schema)
        return conn

    def thread(self, key, kind='user', *, archived=0, source='vscode', agent=None):
        self.state.execute('INSERT INTO threads VALUES (?,?,?,?,?,?,?)',
                           (key, NOW, archived, source, kind, agent, 'PRIVATE TITLE'))

    def turn(self, key, status, end=None, *, start=NOW-10, order=1, root=None):
        self.history.execute('INSERT INTO thread_turns VALUES (?,?,?,?,?,?,?)',
                             (key, f'turn-{order}', order, status, start, end, root))

    def read(self):
        rows = codex.collect(self.home, NOW)
        self.assertNotIn('PRIVATE', repr(rows))
        self.assertEqual(len(rows), len({row[0] for row in rows}))
        return rows

    def test_latest_turn_only_with_explicit_evidence(self):
        self.thread('PRIVATE-main')
        self.turn('PRIVATE-main', 'completed', NOW-8)
        self.turn('PRIVATE-main', 'inProgress', start=NOW-5, order=2)
        self.thread('PRIVATE-scheduled', 'automation')
        self.turn('PRIVATE-scheduled', 'failed', NOW-4)
        rows = self.read()
        self.assertCountEqual([r[1:] for r in rows],
                              [('running', NOW-5, 'code'), ('failed', NOW-4, 'automation')])
        self.assertEqual(rows, self.read())
        self.history.execute("UPDATE thread_turns SET status='completed',completed_at=? WHERE rollout_ordinal=2",
                             (NOW,))
        updated = self.read()
        self.assertEqual({r[0] for r in rows}, {r[0] for r in updated})
        self.assertIn(('done', NOW, 'code'), [r[1:] for r in updated])

    def test_ignore_interrupted_missing_stale_unknown_and_future(self):
        self.assertEqual(self.read(), [])
        self.thread('catalog-only')
        for key, status, start, end in [
            ('abort', 'interrupted', NOW-4, NOW),
            ('stale', 'inProgress', NOW-86400, None),
            ('bad', 'completed', NOW-1, None),
            ('old', 'completed', MIDNIGHT-10, MIDNIGHT-1),
            ('future', 'completed', NOW-3, NOW+1),
            ('reverse', 'failed', NOW, NOW-1),
            ('other', 'unknown', NOW-1, NOW),
            ('contradiction', 'inProgress', NOW-5, NOW),
        ]:
            self.thread(key)
            self.turn(key, status, end, start=start)
        self.assertEqual(self.read(), [])
        self.thread('new-day')
        self.turn('new-day', 'completed', MIDNIGHT, start=MIDNIGHT-43200)
        self.assertEqual([r[1:] for r in self.read()], [('done', MIDNIGHT, 'code')])

    def test_exclude_subagents_even_with_misleading_completed_turn(self):
        self.thread('spawned')
        self.state.execute("INSERT INTO thread_spawn_edges VALUES ('spawned')")
        self.thread('sub', 'subagent')
        self.thread('agent', agent='child')
        self.thread('archived', archived=1)
        self.thread('tool', source='injected')
        for key in ('spawned', 'sub', 'agent', 'archived', 'tool'):
            self.turn(key, 'completed', NOW)
        self.thread('nested')
        self.turn('nested', 'completed', NOW, root='different')
        self.assertEqual(self.read(), [])

    def test_running_across_midnight_requires_recent_turn_activity(self):
        self.thread('long')
        self.turn('long', 'inProgress', start=NOW-3600)
        self.history.execute("INSERT INTO thread_items VALUES ('long','other',1,?,NULL,NULL)", (NOW*1000,))
        self.assertEqual(self.read(), [])
        self.history.execute("INSERT INTO thread_items VALUES ('long','turn-1',2,?,NULL,?)",
                             ((NOW-1000)*1000, (NOW-12)*1000))
        self.assertEqual([r[1:] for r in self.read()], [('running', NOW-12, 'code')])

    def desktop(self, name='codex.db'):
        (self.root / 'sqlite').mkdir(exist_ok=True)
        return self.create('sqlite/' + name, """
            CREATE TABLE automation_runs(thread_id TEXT PRIMARY KEY, status TEXT,
                created_at INTEGER, updated_at INTEGER, inbox_summary TEXT);
        """)

    def test_explicit_scheduled_states_only_and_no_double_counting(self):
        db = self.desktop()
        for key in ('latest', 'aborted'):
            self.thread(key, 'automation')
        self.turn('latest', 'failed', NOW)
        self.turn('aborted', 'interrupted', NOW)
        self.thread('child', 'subagent', agent='child')
        for key, state, created, updated in [
            ('latest', 'COMPLETED', NOW-50, NOW-5),
            ('aborted', 'RUNNING', NOW-50, NOW-5),
            ('child', 'COMPLETED', NOW-50, NOW-5),
            ('scheduled', 'QUEUED', NOW-50, NOW-5),
            ('old', 'RUNNING', NOW-9999, NOW-9500),
            ('opened', 'COMPLETED', MIDNIGHT-8000, NOW-5),
            ('PRIVATE-confirm', 'WAITING_FOR_APPROVAL', NOW-30, NOW-1),
            ('PRIVATE-active', 'IN_PROGRESS', NOW-30, NOW-2),
            ('PRIVATE-run', 'COMPLETED', NOW-30, NOW-3),
        ]:
            db.execute('INSERT INTO automation_runs VALUES (?,?,?,?,?)',
                       (key, state, created*1000, updated*1000, 'PRIVATE SUMMARY'))
        self.assertCountEqual([r[1:] for r in self.read()], [
            ('failed', NOW, 'automation'), ('waiting', NOW-1, 'automation'),
            ('running', NOW-2, 'automation'), ('done', NOW-3, 'automation')])

    def test_automation_metadata_when_local_turn_source_is_absent(self):
        self.history.execute('DROP TABLE thread_turns')
        db = self.desktop('codex-dev.db')
        self.assertEqual(self.read(), [])
        db.execute('INSERT INTO automation_runs VALUES (?,?,?,?,NULL)',
                   ('PRIVATE-run', 'FAILED', (NOW-50)*1000, NOW*1000))
        self.assertEqual([r[1:] for r in self.read()], [('failed', NOW, 'automation')])

    def test_read_only_wal_and_no_temporary_files(self):
        for db in [self.state, self.history]:
            db.execute('PRAGMA journal_mode=WAL')
        self.thread('w')
        self.turn('w', 'inProgress')
        before = set(self.root.iterdir())
        self.assertEqual(len(self.read()), 1)
        self.assertEqual(set(self.root.iterdir()), before)
        self.assertEqual(self.history.execute('SELECT count(*) FROM thread_turns').fetchone(), (1,))

    def test_missing_or_unsafe_source_is_unavailable(self):
        with self.assertRaises(OSError):
            codex.collect(self.home / 'missing', NOW)
        db = self.root / 'state_5.sqlite'
        self.state.close()
        db.rename(self.root / 'fixture')
        db.symlink_to(self.root / 'fixture')
        with self.assertRaises(OSError):
            self.read()

    def test_symlinked_sidecar_is_not_read(self):
        (self.root / 'thread_history_1.sqlite-wal').symlink_to(self.root / 'missing')
        with self.assertRaises(OSError):
            self.read()

    def test_unknown_schema_is_not_an_idle_report(self):
        self.history.execute('DROP TABLE thread_turns')
        with self.assertRaises(OSError):
            self.read()

    def test_center_receipts_cross_midnight_and_turn_scoping(self):
        self.assertTrue(codex.present(self.home))
        self.assertFalse(codex.present(self.home/'missing'))
        for key in ('read', 'unread', 'old', 'missing', 'stale', 'dangling'):
            self.thread(key)
            stamp = MIDNIGHT-86400 if key == 'old' else NOW-10
            self.turn(key, 'completed', stamp-1, start=stamp-2)
            self.turn(key, 'completed', stamp, start=stamp-1, order=2)
        self.state.executescript("""
            ALTER TABLE threads ADD COLUMN name TEXT;
            UPDATE threads SET name=id, title='PRIVATE ORIGINAL';
            UPDATE threads SET name='修复图标',updated_at=updated_at-86400 WHERE id='old';
            UPDATE threads SET name='/private/path' WHERE id='dangling';
            CREATE TABLE thread_read_receipts(thread_id TEXT PRIMARY KEY,
                          first_unread_turn TEXT,last_published_turn TEXT);
            INSERT INTO thread_read_receipts VALUES
                ('old','turn-1','turn-2'),('read',NULL,'turn-2'),
                ('unread','turn-2','turn-2'),('stale',NULL,'turn-1'),
                ('dangling','other-thread-turn','turn-2');
        """)
        rows = codex.collect_center(self.home, NOW)
        self.assertNotIn('PRIVATE', str(rows))
        self.assertNotIn('/private', str(rows))
        self.assertEqual({r[4]: r[5] for r in rows},
                         {'read':False, 'unread':True, '修复图标':True, 'missing':None,
                          'stale':None, '':None})
        self.assertEqual(len(self.read()), 5)
        first = next(row[0] for row in rows if row[4]=='unread')
        self.turn('unread', 'completed', NOW, order=3)
        row = next(r for r in codex.collect_center(self.home, NOW) if r[4]=='unread')
        self.assertNotEqual(first, row[0])
        self.assertIsNone(row[5])
        self.state.execute("UPDATE thread_read_receipts SET first_unread_turn=NULL WHERE thread_id='old'")
        self.assertEqual(len(codex.collect_center(self.home, NOW)), 5)

    def test_center_interruption_approval_input_and_failed_sources(self):
        self.thread('interrupted')
        self.turn('interrupted','interrupted',NOW-5)
        self.thread('running','automation')
        self.turn('running','inProgress')
        db = self.desktop()
        db.execute('ALTER TABLE automation_runs ADD COLUMN read_at INTEGER')
        for key, status, read in [('approval','WAITING_FOR_APPROVAL',None),
                                  ('running','WAITING_FOR_INPUT',None),
                                  ('new','COMPLETED',None),
                                  ('opened','COMPLETED',NOW*1000)]:
            db.execute('INSERT INTO automation_runs VALUES (?,?,?,?,?,?)',
                       (key, status, (NOW-10)*1000,(NOW-2)*1000,'PRIVATE',read))
        rows = codex.collect_center(self.home, NOW)
        self.assertCountEqual([(r[1], r[4], r[5]) for r in rows],
                              [('interrupted','',None), ('approval','',None), ('waiting','',None),
                               ('done','',True), ('done','',False)])
        self.assertEqual(len(self.read()), 4)
        db.execute('DELETE FROM automation_runs')
        self.history.execute('DROP TABLE thread_turns')
        with self.assertRaises(OSError):
            codex.collect_center(self.home, NOW)

    def test_center_pending_and_unread_can_span_midnight(self):
        db = self.desktop()
        db.execute('ALTER TABLE automation_runs ADD COLUMN read_at INTEGER')
        for key, status, seconds in [('pending','WAITING_FOR_APPROVAL',3600),
                                     ('unknown','RUNNING',3600),
                                     ('expired','WAITING_FOR_INPUT',86401),
                                     ('unread','COMPLETED',86401)]:
            stamp = (NOW-seconds)*1000
            db.execute('INSERT INTO automation_runs VALUES (?,?,?,?,NULL,NULL)',
                       (key, status, stamp-1000,stamp))
        self.assertCountEqual([(r[1],r[5]) for r in codex.collect_center(self.home, NOW)],
                              [('approval',None), ('done',True)])
        self.assertEqual(self.read(),[])
