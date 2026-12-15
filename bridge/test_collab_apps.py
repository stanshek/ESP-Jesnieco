import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import collab_apps as apps


NOW = 1_797_302_400
SESSION = 'session-aaaaaaaa-cccc-dddd-eeee-000000000000'


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data))
    os.utime(path, (NOW, NOW))


class DesktopTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)

    def test_installation_and_process_do_not_invent_work(self):
        for name, (stem, _) in apps.APPS.items():
            self.assertFalse(apps.present(name, self.home))
            write(self.home / 'Applications' / (stem + '.app') / 'Contents/Info.plist', {})
            self.assertTrue(apps.present(name, self.home))
            with self.assertRaises(OSError):
                apps.collect_center(name, self.home, NOW)
        self.assertFalse(apps.present('Claude Code', self.home))

    @patch.object(apps.subprocess, 'run')
    def test_process_metadata_unknown_and_known(self, run):
        run.return_value.stdout = b'01101\n'
        self.assertEqual(apps.running_apps(), {'Gemini', 'Muse', 'Antigravity'})
        run.return_value.stdout = b'00000\n'
        self.assertEqual(apps.running_apps(), set())
        run.return_value.stdout = b'00\n'
        self.assertIsNone(apps.running_apps())
        run.side_effect = subprocess.TimeoutExpired('processes', 2)
        self.assertIsNone(apps.running_apps())

    @staticmethod
    def bot(key, **changes):
        return dict({'id': key, 'name': '项目助手', 'hasUnread': True, 'unreadCount': 6,
                     'lastActivityAt': (NOW-90000)*1000, 'awaitingUserResponse': None,
                     'title': 'private title', 'lastEntry': {'text': 'private text'}}, **changes)

    def grok(self, *rows):
        root = self.home / apps.GROK
        write(root.parent / 'desktop-status.json', {'signedIn': True})
        write(apps._blob(root, 'sand.client.slice.client-meta.account-slot'),
              {'value': 'test|me', 'schemaVersion': 1})
        roster = apps._blob(root, 'sand.client.slice.account.test%7Cme.roster.last-roster')
        write(roster, {'value': {'rows': list(rows)}, 'schemaVersion': 4})
        return roster

    def test_unread_counts_conversations_across_midnight_not_finished_jobs(self):
        path = self.grok(self.bot('private1'), self.bot('private2', hasUnread=False),
                         self.bot('private3', isRemovedFromSidebar=True),
                         self.bot('private4', isHiddenFromSidebar=True),
                         self.bot('private5', isGroup=True), self.bot('private6', viewerIsOwner=False))
        original = path.read_bytes()
        rows = apps.collect_center('Grok Bot', self.home, NOW)
        self.assertEqual([row[1:] for row in rows], [('unread', NOW-90000, 'chat', '项目助手', True)])
        self.assertNotIn('private', repr(rows))
        self.assertEqual(path.read_bytes(), original)
        self.grok(self.bot('private1', hasUnread=False))
        self.assertEqual(apps.collect_center('Grok Bot', self.home, NOW), [])

    def test_pending_input_outranks_unread_and_never_grants_approval(self):
        self.grok(self.bot('private1', name='/private/path', awaitingUserResponse={
            'reason': 'private reason', 'since': (NOW-21)*1000}))
        rows = apps.collect_center('Grok Bot', self.home, NOW)
        self.assertEqual([r[1:] for r in rows], [('waiting', NOW-21, 'chat', '', True)])
        self.assertNotIn('private', repr(rows))
        self.grok(self.bot('private1', awaitingUserResponse={'since': (NOW-15)*1000}))
        self.assertNotEqual(rows[0][0], apps.collect_center('Grok Bot', self.home, NOW)[0][0])

    def test_signed_out_unsupported_corrupt_or_replaced_roster_is_unavailable(self):
        path = self.grok(self.bot('private1'))
        write(path.parent.parent / 'desktop-status.json', {'signedIn': False})
        with self.assertRaises(OSError):
            apps.collect_center('Grok Bot', self.home, NOW)
        for item in [{'schemaVersion': 5, 'value': {'rows': []}},
                     {'schemaVersion': 4, 'value': {'rows': {}}}, {'value': {}}, {}]:
            self.grok()
            write(path, item)
            with self.assertRaises(OSError):
                apps.collect_center('Grok Bot', self.home, NOW)
        path.rename(path.parent / 'elsewhere')
        path.symlink_to('elsewhere')
        with self.assertRaises(OSError):
            apps.collect_center('Grok Bot', self.home, NOW)

    def board(self, *states, opened=False, updated=NOW-5, questions=(), archived=False):
        root = self.home / apps.DSH
        write(root / 'workspace.json', {'global': {'archivedSessionIds': [SESSION] if archived else []}})
        path = root / 'session_projcache/sessions' / (SESSION + '.json')
        tree = {'id': 'private-tree', 'title': '编译', 'description': 'private content',
                'tasks': [{'status': s, 'updatedAt': updated*1000} for s in states]}
        view = {'activeTreeId': tree['id'], 'trees': [
            {'id': 'archived', 'tasks': [{'status': 'blocked'}]}, tree]}
        write(path, {'version': 7, 'record': {'rows': {
            'timeline': {'ver': 9, 'seq': 47, 'val': {'view': view}},
            'userQuestions': {'ver': 2, 'seq': 47, 'val': {'questions': {'active': list(questions)}}},
            'sessionListMetadata': {'val': {'lastPromptAt': (updated-10)*1000}},
            'turnBoundary': {'val': {'openTurnStartSeq': 10 if opened else None}},
            'approvalState': {'val': {'policy': 'ask', 'turnOpen': opened}},
        }}})
        return path

    def deepseek(self):
        rows = apps.collect_center('DeepSeek', self.home, NOW)
        self.assertNotIn('private', repr(rows))
        return [r[1:] for r in rows]

    def test_one_board_not_one_completion_per_subtask(self):
        self.board('done', 'done', 'retired')
        self.assertEqual(self.deepseek(), [('done', NOW-5, 'board', '编译', None)])
        self.board('done', updated=NOW-90000)
        self.assertEqual(self.deepseek(), [])
        self.board('blocked', archived=True)
        self.assertEqual(self.deepseek(), [])

    def test_pending_questions_require_open_turn_not_policy(self):
        question = {'state': 'open', 'callId': 'private123'}
        self.board('active', opened=True, questions=[question])
        self.assertEqual(self.deepseek(), [('waiting', NOW-15, 'chat', '', None)])
        self.board('pending', questions=[question])
        self.assertEqual(self.deepseek(), [])
        self.board('pending', opened=True, questions=[dict(question, state='continued')])
        self.assertEqual(self.deepseek(), [])

    def test_interruption_and_running_require_native_evidence(self):
        self.board('active', 'blocked', opened=True)
        self.assertEqual(self.deepseek(), [('interrupted', NOW-5, 'board', '编译', None)])
        self.board('active')
        self.assertEqual(self.deepseek(), [])
        path = self.board('active', opened=True)
        self.assertEqual(self.deepseek(), [('running', NOW-5, 'board', '编译', None)])
        os.utime(path, (NOW-10000, NOW-10000))
        self.assertEqual(self.deepseek(), [])

    def test_invalid_or_oversized_indexes_are_not_zero_results(self):
        path = self.board('unknown')
        with self.assertRaises(OSError):
            self.deepseek()
        with path.open('wb') as out:
            out.truncate(apps.MAX_BYTES + 1)
        with self.assertRaises(OSError):
            self.deepseek()
