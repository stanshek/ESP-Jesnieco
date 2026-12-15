"""Synthetic Hermes ledgers and Claude task lists. Never inspect the user's home."""
from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest

import collab_local as local

START = int(datetime.fromisoformat('2026-12-14T00:00:00+08:00').timestamp())
NOW = START + 300


def iso(stamp):
    return datetime.fromtimestamp(stamp, timezone.utc).isoformat() if stamp else None


class LocalTasksTest(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.cron = self.home / '.hermes/cron/executions.db'
        self.board = self.home / '.hermes/kanban.db'
        self.tasks = self.home / '.claude/tasks'
        self.cron.parent.mkdir(parents=True)

    def ledger(self, *rows):
        with closing(sqlite3.connect(self.cron)) as db:
            db.execute("""CREATE TABLE executions(id TEXT,status TEXT,started_at TEXT,
                       progress_at TEXT,finished_at TEXT,delivery_outcome TEXT,error TEXT)""")
            db.executemany("INSERT INTO executions VALUES (?,?,?,?,?,?,'private error')", rows)
            db.commit()

    def kanban(self, *rows):
        with closing(sqlite3.connect(self.board)) as db:
            db.execute("""CREATE TABLE tasks(id TEXT, status TEXT, created_at INTEGER,
                       started_at INTEGER, last_heartbeat_at INTEGER, completed_at INTEGER,
                       claim_expires INTEGER, body TEXT)""")
            db.executemany("INSERT INTO tasks VALUES (?,?,?,?,?,?,?,'private text')", rows)
            db.commit()

    def task(self, folder, status, updated, name='1'):
        path = self.tasks / folder / (name + '.json')
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({'id': name, 'status': status, 'description': 'private text'}))
        os.utime(path, (updated, updated))
        return path

    def test_completion_is_an_execution_not_a_delivery(self):
        old = iso(NOW - 7201)
        self.ledger(('private-1', 'completed', old, None, iso(START), 'failed'),
                    ('private-2', 'completed', old, None, iso(START), 'queued'),
                    ('private-3', 'failed', old, None, iso(NOW), 'delivered'),
                    ('private-4', 'completed', old, None, iso(START - 1), 'delivered'),
                    ('private-5', 'failed', old, None, iso(NOW + 1), 'failed'),
                    ('private-6', 'running', old, iso(START - 1), None, None),
                    ('private-7', 'running', old, None, None, None),
                    ('private-8', 'missed', None, None, iso(NOW), None),
                    ('private-9', 'unknown', old, None, iso(NOW), None),
                    ('private-10', 'cancelled', old, None, iso(NOW), None),
                    ('private-11', 'claimed', None, None, None, None))
        data = self.cron.read_bytes()
        rows = local.collect_hermes(self.home, NOW)
        self.assertEqual(Counter(r[1:] for r in rows),
                         Counter({('done', START, 'job'): 2, ('failed', NOW, 'job'): 1,
                                  ('running', START - 1, 'job'): 1}))
        self.assertNotIn('private', str(rows))
        self.assertEqual(len({r[0] for r in rows}), 4)
        self.assertEqual(data, self.cron.read_bytes())
        self.assertEqual(list(self.cron.parent.iterdir()), [self.cron])

    def test_board_lease_and_review_across_midnight(self):
        old = NOW - 86400
        self.kanban(('a', 'done', old, old, None, START, None),
                    ('b', 'done', old, old, None, START - 1, None),
                    ('c', 'running', old, old, NOW - 1, None, NOW + 60),
                    ('d', 'running', old, old, NOW - 1, None, NOW - 1),
                    ('e', 'running', old, old, None, None, None),
                    ('f', 'blocked', old, old, None, None, None),
                    ('g', 'review', old, old, NOW - 10, None, None),
                    ('h', 'scheduled', NOW, None, None, None, None),
                    ('i', 'ready', NOW, None, None, None, None))
        self.ledger(('a', 'completed', iso(old), None, iso(START), 'suppressed'))
        rows = local.collect_hermes(self.home, NOW)
        self.assertCountEqual([r[1:] for r in rows],
                              [('done', START, 'job'), ('done', START, 'board'),
                               ('waiting', old, 'board'), ('waiting', NOW - 10, 'board'),
                               ('running', NOW - 1, 'board')])
        self.assertEqual(len({r[0] for r in rows}), 5)

    def test_unavailable_empty_and_partial_sources(self):
        self.cron.write_bytes(b'broken')
        with self.assertRaises(OSError):
            local.collect_hermes(self.home, NOW)
        self.kanban()
        self.assertEqual(local.collect_hermes(self.home, NOW), [])
        self.board.with_name('kanban.db-wal').symlink_to(self.cron)
        with self.assertRaises(OSError):
            local.collect_hermes(self.home, NOW)
        with self.assertRaises(OSError):
            local.collect_claude(self.home, NOW)
        self.tasks.mkdir(parents=True)
        self.assertEqual(local.collect_claude(self.home, NOW), [])

    def test_claude_task_list_identity_status_age_and_privacy(self):
        self.task('private-a', 'in_progress', START - 1)
        self.task('private-b', 'pending', NOW)
        self.task('private-c', 'completed', START)
        self.task('private-c', 'failed', NOW, '2')
        self.task('private-d', 'in_progress', NOW - local.CODE_STALE - 1)
        self.task('private-e', 'completed', START - 1)
        self.task('private-f', 'deleted', NOW)
        self.task('private-g', 'failed', NOW + 1)
        rows = local.collect_claude(self.home, NOW)
        self.assertCountEqual([r[1:] for r in rows],
                              [('running', START - 1, 'code'), ('waiting', NOW, 'code'),
                               ('done', START, 'code'), ('failed', NOW, 'code')])
        self.assertEqual(len({r[0] for r in rows}), 4)
        self.assertNotIn('private', str(rows))
        self.assertEqual(rows, local.collect_claude(self.home, NOW))

    def test_claude_corrupt_oversized_and_linked_sources(self):
        path = self.task('a', 'completed', NOW)
        for data in [b'{', b'{}', b'x' * (local.MAX_JSON + 1)]:
            path.write_bytes(data)
            os.utime(path, (NOW, NOW))
            with self.assertRaises(OSError):
                local.collect_claude(self.home, NOW)
        self.task('a', 'completed', NOW)
        (self.tasks / 'b').symlink_to(path.parent)
        with self.assertRaises(OSError):
            local.collect_claude(self.home, NOW)

    def test_center_board_explicit_wait_and_delivery_not_read(self):
        self.assertFalse(local.present(self.home))
        self.ledger(('cron','completed',iso(NOW-60),None,iso(NOW-20),'delivered'))
        self.kanban(('manual','blocked',NOW-60,None,None,None,None),
                    ('auto','blocked',NOW-60,None,None,None,None),
                    ('r','review',NOW-60,None,None,None,None))
        self.assertTrue(local.present(self.home))
        self.assertEqual(len(local.collect_center(self.home, NOW)), 4)
        with closing(sqlite3.connect(self.board)) as db:
            db.executescript("""
                ALTER TABLE tasks ADD COLUMN title TEXT;
                ALTER TABLE tasks ADD COLUMN block_kind TEXT;
                UPDATE tasks SET title='修复问题',block_kind='needs_input' WHERE id='manual';
                UPDATE tasks SET block_kind='dependency' WHERE id='auto';
                UPDATE tasks SET title='/private/user/file' WHERE id='r';
            """)
        rows = local.collect_center(self.home, NOW)
        self.assertCountEqual([(r[1],r[4],r[5]) for r in rows],
                              [('waiting','修复问题',None),('waiting','',None),('done','',None)])
        self.assertEqual(len(local.collect_hermes(self.home, NOW)),4)

    def test_title_allowlist(self):
        self.assertEqual(local.safe_title('  修复  UI 显示  '), '修复 UI 显示')
        self.assertEqual(local.safe_title('Token Monitor'), 'Token Monitor')
        for value in (None,123,b'title','中文\n多行', 'https://example.com', 'example.com',
                      'C:\\Users\\private','~/.config', 'sk-test', 'API Key ABC', '密码1234',
                      'a'*41, 'Token-123456789', 'Bearer X', 'PIN 5678', '例子sk-test', 'a@example.org'):
            self.assertEqual(local.safe_title(value),'',repr(value))

    def test_center_uses_only_dedicated_cron_job_names(self):
        ids = ['named','missing','path','dupe','unsafe','fallback','blank','null']
        self.ledger(*[(x,'completed',iso(NOW-60),None,iso(NOW-20),'delivered') for x in ids])
        with closing(sqlite3.connect(self.cron)) as db:
            db.executescript("ALTER TABLE executions ADD COLUMN job_id TEXT;"
                             "UPDATE executions SET job_id='job-'||id;")
        catalog = self.cron.with_name('jobs.json')
        jobs = [{'id':'job-named','name':'每日摘要','prompt':'Private','script':'Private'},
                {'id':'job-path','name':'/private/a'},
                {'id':'job-dupe','name':'旧任务'}, {'id':'job-dupe','name':'新任务'},
                {'id':'job-unsafe','name':'API Key XYZ'},
                {'id':'job-fallback','name':'Private','prompt':'Private'},
                {'id':'job-blank','name':'','message':'Private','deliver':'Private'},
                {'id':'job-null','name':None,'script':'Private'}]
        catalog.write_text(json.dumps({'jobs':jobs}))
        before = catalog.read_bytes()
        legacy = local.collect_hermes(self.home, NOW)
        center = local.collect_center(self.home, NOW)
        self.assertEqual([row[:4] for row in center], legacy)
        self.assertEqual([row[4] for row in center if row[4]], ['每日摘要'])
        self.assertTrue(all(row[5] is None for row in center))
        self.assertEqual(catalog.read_bytes(),before)
        for bad in (b'{',b'[]',b'x'*(local.MAX_JSON+1)):
            catalog.write_bytes(bad)
            self.assertEqual(local.collect_center(self.home,NOW),[r+('',None) for r in legacy])
        catalog.write_bytes(before)
        catalog.rename(catalog.with_name('fixture'))
        self.assertEqual(local.collect_center(self.home,NOW),[r+('',None) for r in legacy])
        catalog.symlink_to(catalog.with_name('fixture'))
        self.assertEqual(local.collect_center(self.home,NOW),[r+('',None) for r in legacy])


if __name__ == '__main__':
    unittest.main()
