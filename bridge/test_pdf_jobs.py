"""No real phone, user files or network are needed for background PDF tests."""
from pathlib import Path
import socket
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

import owner_access as a
import owner_runtime as runtime
import pdf_jobs


class JobTests(unittest.TestCase):
    def setUp(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.access = a.Access(directory, 'unit.invalid', '')
        self.cookie = self.access.pair(a.ticket(directory))
        self.grant = self.access.grant()
        self.args = dict(path='~/Documents', pattern='灯塔', file_glob='*.pdf')
        self.cancel = threading.Event()

    def ask(self, q):
        with patch.object(runtime, 'invoke', side_effect=AssertionError('no model required')):
            return runtime.ask(self.access, self.grant, q, self.cancel)

    def test_progress_results_cancel_and_expiry(self):
        job = self.access.pdf_job = pdf_jobs.Job(self.args)
        job.progress = (9, 170)
        self.assertIn('9 页', self.ask('查看搜索进度。'))
        self.assertIn('170 页', self.ask('PDF搜索进度'))
        job.result = {'total_count': 1, 'pdf_pages_scanned': 170, 'matches': [
            {'path': '/example.pdf', 'matched': False, 'page': 169, 'content': '无关片段'},
            {'path': '/example.pdf', 'matched': True, 'page': 170, 'content': '灯塔 5049'}]}
        job.done.set()
        reply = self.ask('查看搜索结果。')
        self.assertIn('第 170 页', reply)
        self.assertIn('灯塔 5049', reply)
        self.assertNotIn('无关片段', reply)
        job.result['matches'].append({'path': '/example.pdf', 'page': 173, 'content': '灯塔 0144'})
        job.result.update(pdf_pages_scanned=173, total_count=2)
        self.assertIn('第 170、173 页', self.ask('查看搜索结果'))
        self.assertIn('已停止', self.ask('停止文档搜索'))
        self.assertIsNone(job.result)
        self.assertIsNone(self.access.pdf_job)
        expired = self.access.pdf_job = pdf_jobs.Job(self.args)
        expired.expires = time.monotonic() - 1
        expired.result = {'total_count': 0}
        self.assertTrue(self.access.valid(self.grant))
        self.assertIsNone(self.access.pdf_job)
        self.assertIsNone(expired.result)

    def test_lock_clears_active_job_and_invalidates_old_grant(self):
        job = self.access.pdf_job = pdf_jobs.Job(self.args)
        self.access.command(self.cookie, 'lock')
        self.assertTrue(job.stopped.is_set())
        self.assertIsNone(self.access.pdf_job)
        self.access.command(self.cookie, 'resume')
        self.assertEqual(self.ask('查看搜索结果'), runtime.REVOKED)
        with patch.object(pdf_jobs.Job, 'start') as start:
            result, _ = pdf_jobs.lookup(self.access, self.grant, self.args, time.monotonic()+45, self.cancel)
        self.assertIsNone(result)
        start.assert_not_called()

    def test_only_one_job_and_explicit_followup(self):
        prior = self.access.pdf_job = pdf_jobs.Job(self.args)
        with patch.object(pdf_jobs.Job, 'start') as start:
            result, spoken = pdf_jobs.lookup(self.access, self.grant, self.args, time.monotonic()+45, self.cancel)
        self.assertIsNone(result)
        self.assertIn('正在进行', spoken)
        start.assert_not_called()
        self.assertIs(self.access.pdf_job, prior)
        self.assertIsNone(pdf_jobs.followup(self.access, '网页里写了查看搜索结果'))
        self.assertIsNone(pdf_jobs.followup(self.access, '帮我搜索 PDF 里的进度表'))
        self.assertFalse(pdf_jobs.requested('搜 PDF', dict(self.args, path='~/.ssh')))
        self.assertFalse(pdf_jobs.requested('搜 PDF', dict(self.args, target='files')))

    def test_incomplete_never_reported_as_no_hits_exhaustively(self):
        job = self.access.pdf_job = pdf_jobs.Job(self.args)
        job.done.set()
        job.result = {'total_count': 0, 'pdf_pages_scanned': 22, 'truncated': True}
        self.assertIn('不完整', self.ask('查看搜索结果'))
        job.result = None
        self.assertIn('中断', self.ask('查看搜索结果'))

    def test_approval_must_be_exact_and_single_use(self):
        request = dict(kind='pdf_search', args=self.args)
        auth = dict(kind='tool', name='search_files', args=self.args)
        for messages, expected in [([request], 0),
                                   ([auth, dict(request, args=dict(self.args, pattern='其他'))], 0),
                                   ([auth, request, request], 1)]:
            with self.channel(messages) as channel:
                with patch.object(pdf_jobs, 'lookup', return_value=({'total_count': 0}, None)) as lookup:
                    answer = runtime.wait_for_reply(channel, Mock(), self.access, self.grant, '搜索PDF里的灯塔',
                                                    time.monotonic()+10, self.cancel)
                self.assertEqual(answer, runtime.DENIED)
                self.assertEqual(lookup.call_count, expected)

    def channel(self, messages):
        local, peer = socket.socketpair()
        self.addCleanup(peer.close)
        # Use mock reads to avoid file buffering coalescing packets before select().
        for _ in messages:
            peer.sendall(b'1')
        self.enterContext(patch.object(runtime, 'read', side_effect=messages))
        return local
