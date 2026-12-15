"""Run the real isolated search worker against generated documents in a synthetic HOME."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import time
import owner_access
import pdf_jobs
import unittest
from unittest.mock import patch

from build_reader import build_reader
import content_search as c
import document_reader


class DocumentSearchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        space = tempfile.TemporaryDirectory()
        cls.addClassCleanup(space.cleanup)
        cls.base = Path(space.name).resolve()
        source = Path(__file__).resolve().parent
        for name in ('content_search.py', 'document_reader.py', 'docx_text.py'):
            shutil.copyfile(source / name, cls.base / name)
        build_reader(cls.base)
        subprocess.run(['/usr/bin/swift', str(source.parent / 'checks/DocumentFixtures.swift')],
                       cwd=cls.base, check=True, timeout=75)
        for ext in ('doc', 'docx'):
            doc = subprocess.run(['/usr/bin/textutil', '-stdin', '-format', 'txt', '-inputencoding', 'UTF-8',
                                  '-convert', ext, '-stdout'], input='测试合同 5817\n测试合同 密码=demo'.encode(),
                                 cwd=cls.base, capture_output=True, check=True, timeout=10)
            (cls.base / ('sample.' + ext)).write_bytes(doc.stdout)

    def setUp(self):
        space = tempfile.TemporaryDirectory(dir=self.base)
        self.addCleanup(space.cleanup)
        home = Path(space.name)
        self.enterContext(patch.dict(os.environ, HOME=str(home)))
        self.enterContext(patch.object(c, '__file__', str(self.base / 'content_search.py')))
        self.docs = home / 'Documents'
        self.docs.mkdir()

    def query(self, **args):
        request = dict(pattern='测试合同', path='~/Documents')
        request.update(args)
        self.assertTrue(c.can_search(request))
        result = json.loads(c.search(request))
        self.assertNotIn('error', result)
        return result

    def assert_complete_pdf(self, result, pages):
        self.assertNotIn('truncated', result)
        self.assertEqual(result.get('incomplete_documents', 0), 0)
        self.assertEqual((result['pdf_pages_scanned'], result['pdf_pages_total']), (pages, pages))

    def test_text_and_word_and_pdf(self):
        for ext in ('pdf', 'doc', 'docx'):
            shutil.copyfile(self.base / ('sample.' + ext), self.docs / ('资料.' + ext.upper()))
        (self.docs / '笔记.txt').write_text('测试合同')
        self.assertEqual(self.query()['total_count'], 4)
        hit = self.query(file_glob='**/*.{docx,pdf,doc}', context=1)
        self.assertNotIn('truncated', hit)
        self.assertNotIn('demo', str(hit))
        self.assertEqual([m['matched'] for m in hit['matches'] if 'page' in m], [True, False])
        self.assertEqual(len({m['path'] for m in hit['matches']}), 3)
        self.assertEqual(self.query(file_glob='*.doc*')['total_count'], 2)
        for ext in ('doc', 'docx'):
            row, = self.query(file_glob='*.' + ext)['matches']
            self.assertIn('5817', row['content'])
            self.assertNotIn('page', row)
        pdf, = self.query(file_glob='*.pdf')['matches']
        self.assertEqual((pdf['page'], pdf['ocr']), (1, False))
        self.assertIn('2026', pdf['content'])

    def test_pdf_pagination_and_ocr(self):
        pdf = self.docs / '正文.pdf'
        shutil.copyfile(self.base / 'two.pdf', pdf)
        self.assertEqual(self.query(output_mode='count')['counts'], {str(pdf): 2})
        self.assertEqual(self.query(output_mode='files_only')['files'], [str(pdf)])
        self.assertEqual(self.query(offset=1)['matches'][0]['page'], 2)
        shutil.copyfile(self.base / 'image.pdf', pdf)
        hit, = self.query(path=str(pdf))['matches']
        self.assertTrue(hit['ocr'])
        self.assertTrue(hit['matched'])
        self.assertIn('2026', hit['content'])
        self.assertNotIn('3194', hit['content'])
        self.assertEqual(hit['page'], 1)
        shutil.copyfile(self.base / 'scan.pdf', pdf)
        scan = self.query(pattern='3194|4186')
        self.assert_complete_pdf(scan, 3)
        self.assertEqual([(r['page'], r['ocr']) for r in scan['matches']], [(1, True), (2, True), (3, True)])
        self.assertIn('蓝鲸项目', scan['matches'][-1]['content'])

    def test_long_job_result_and_real_worker_cancellation(self):
        shutil.copyfile(self.base / 'fullscan.pdf', self.docs / '扫描件.pdf')
        args = {'pattern': '灯塔计划', 'path': str(self.docs), 'file_glob': '*.pdf'}
        state = self.docs.parent / 'state'
        state.mkdir(mode=0o700)
        access = owner_access.Access(state, 'unit.invalid', '')
        cookie = access.pair(owner_access.ticket(state))
        grant = access.grant()
        try:
            for stop in (True, False):
                with patch.object(pdf_jobs, 'FOREGROUND', 0):
                    data, spoken = pdf_jobs.lookup(access, grant, args, time.monotonic()+45, threading.Event())
                self.assertIsNone(data)
                self.assertIn('查看搜索结果', spoken)
                job = access.pdf_job
                if stop:
                    proc = job.proc
                    self.assertIsNotNone(proc)
                    self.assertIsNone(proc.poll())
                    access.command(cookie, 'lock')
                    self.assertTrue(job.done.wait(4))
                    self.assertIsNotNone(proc.poll())
                    self.assertIsNone(job.result)
                    self.assertIsNone(access.pdf_job)
                    access.command(cookie, 'resume')
                    grant = access.grant()
                else:
                    self.assertTrue(job.done.wait(25))
                    self.assertEqual(job.progress, (12, 12))
                    self.assert_complete_pdf(job.result, 12)
                    spoken = pdf_jobs.followup(access, '请查看搜索结果。')
                    self.assertIn('第 12 页', spoken)
                    self.assertIn('8461', spoken)
        finally:
            access.command(cookie, 'lock')

    def test_last_scanned_page(self):
        pdf = self.docs / '全扫描.pdf'
        shutil.copyfile(self.base / 'fullscan.pdf', pdf)
        result = self.query(path=str(pdf), pattern='灯塔计划')
        self.assert_complete_pdf(result, 12)
        row, = result['matches']
        self.assertEqual((row['page'], row['ocr'], row['matched']), (12, True, True))
        self.assertIn('8461', row['content'])

    def test_mixed_pdf_and_aggregate_page_counts(self):
        mixed = self.docs / '混合.pdf'
        shutil.copyfile(self.base / 'mixed.pdf', mixed)
        shutil.copyfile(self.base / 'two.pdf', self.docs / '文字.pdf')
        result = self.query(pattern='3194|2759|4908|6513')
        self.assert_complete_pdf(result, 6)
        rows = [r for r in result['matches'] if r['path'] == str(mixed)]
        self.assertEqual([(r['page'], r['ocr']) for r in rows], [(1, False), (2, True), (3, False), (4, True)])
        self.assertIn('天文台编号', rows[-1]['content'])
        self.assertEqual(result['total_count'], 6)

    def test_all_text_pages_and_last_page(self):
        pdf = self.docs / '长文.pdf'
        shutil.copyfile(self.base / 'pages.pdf', pdf)
        pages = self.query(output_mode='count')
        self.assert_complete_pdf(pages, 151)
        self.assertEqual(pages['counts'], {str(pdf): 151})
        last = self.query(pattern='深海基地')
        self.assert_complete_pdf(last, 151)
        row, = last['matches']
        self.assertEqual((row['page'], row['ocr']), (151, False))
        self.assertIn('7305', row['content'])
        limited = self.query(limit=1)
        self.assertEqual(len(limited['matches']), 1)
        self.assertEqual(limited['total_count'], 151)
        self.assertEqual((limited['pdf_pages_scanned'], limited['pdf_pages_total']), (151, 151))
        self.assertTrue(limited['results_limited'])
        self.assertNotIn('total_count_is_lower_bound', limited)

    def test_pdf_over_word_size_limit(self):
        self.assertEqual(document_reader.MAX_BYTES, 16 << 20)
        self.assertEqual(document_reader.PDF_MAX_BYTES, 128 << 20)
        pdf = self.docs / '大文件.pdf'
        # Insert legal PDF whitespace before the cross-reference table. Keep
        # object offsets intact and point startxref to the table's new offset.
        head, _, tail = (self.base / 'sample.pdf').read_bytes().rpartition(b'startxref')
        offset = int(tail.split()[0])
        self.assertTrue(head[offset:].startswith(b'xref'))
        with pdf.open('wb') as out:
            out.write(head[:offset])
            out.write(b' ' * document_reader.MAX_BYTES)
            new_offset = out.tell()
            out.write(head[offset:])
            out.write(f'startxref\n{new_offset}\n%%EOF\n'.encode())
        self.assertGreater(pdf.stat().st_size, document_reader.MAX_BYTES)
        result = self.query(path=str(pdf))
        self.assert_complete_pdf(result, 1)
        self.assertIn('2026', result['matches'][0]['content'])

    def test_stream_resume_keeps_original_page_numbers(self):
        data = (self.base / 'mixed.pdf').read_bytes()
        with patch.object(document_reader, '_READER', self.base / 'DocumentText'):
            pages = list(document_reader.stream_pdf(data, seconds=15, start=2))
        self.assertEqual([(p['page'], p['ocr'], n) for p, n in pages], [(2, True, 4), (3, False, 4), (4, True, 4)])
        self.assertTrue(all(not page['partial'] for page, _ in pages))
        self.assertIn('6513', pages[-1][0]['text'])

    def test_invalid_documents_do_not_hide_other_results(self):
        shutil.copyfile(self.base / 'locked.pdf', self.docs / '加密.pdf')
        for ext in ('pdf', 'doc', 'docx'):
            (self.docs / ('无效.' + ext)).write_text('测试合同')
        for ext in ('docx', 'doc', 'pdf'):
            limit = document_reader.PDF_MAX_BYTES if ext == 'pdf' else document_reader.MAX_BYTES
            with (self.docs / ('过大.' + ext)).open('wb') as f:
                f.truncate(limit + 1)
        shutil.copyfile(self.base / 'sample.docx', self.docs / '可读.docx')
        got = self.query()
        self.assertEqual(got['total_count'], 1)
        self.assertEqual(got['incomplete_documents'], 7)
        self.assertTrue(got['truncated'])
        self.assertIn('warning', got)

    def test_links_and_secrets_and_replaced_directories(self):
        other = self.base / 'sample.pdf'
        (self.docs / '链接.pdf').symlink_to(other)
        os.link(other, self.docs / '硬链接.pdf')
        for name in ('.hidden.pdf', '密码.pdf', 'credential.pdf'):
            shutil.copyfile(other, self.docs / name)
        self.assertEqual(self.query()['total_count'], 0)
        sub = self.docs / '项目'
        sub.mkdir()
        shutil.copyfile(other, sub / 'sample.pdf')
        search = c._Search({'pattern': '测试合同'})
        visit = search.visit_path

        def swap(path, *, queued=False):
            if queued:
                sub.rename(self.docs / 'old')
                sub.symlink_to(self.base, target_is_directory=True)
            visit(path, queued=queued)

        with (patch.object(search, 'visit_path', swap), patch.object(document_reader, 'extract') as extract,
              patch.object(document_reader, 'stream_pdf') as stream):
            got = search.run((self.docs,))
        extract.assert_not_called()
        stream.assert_not_called()
        self.assertTrue(got['truncated'])
        self.assertEqual(got['total_count'], 0)

    def test_text_results_survive_a_document_timeout(self):
        shutil.copyfile(self.base / 'sample.pdf', self.docs / '普通.pdf')
        (self.docs / '普通.txt').write_text('测试合同')
        with patch.object(document_reader, 'stream_pdf', side_effect=subprocess.TimeoutExpired('reader', 4)):
            got = c._Search({'pattern': '测试合同'}).run((self.docs,))
        self.assertEqual(got['total_count'], 1)
        self.assertEqual(got['incomplete_documents'], 1)
        self.assertTrue(got['truncated'])

    def test_empty_page_does_not_hide_later_hits(self):
        shutil.copyfile(self.base / 'two.pdf', self.docs / '部分空白.pdf')
        pages = [({'page': 1, 'text': '', 'ocr': True, 'partial': True}, 2),
                 ({'page': 2, 'text': '测试合同', 'ocr': False, 'partial': False}, 2)]
        with patch.object(document_reader, 'stream_pdf', return_value=(p for p in pages)):
            got = c._Search({'pattern': '测试合同'}).run((self.docs,))
        self.assertEqual((got['pdf_pages_scanned'], got['pdf_pages_total']), (2, 2))
        self.assertEqual([r['page'] for r in got['matches']], [2])
        self.assertEqual(got['incomplete_documents'], 1)
        self.assertTrue(got['truncated'])

    def test_interrupted_pdf_keeps_hits_and_page_counts(self):
        pdf = self.docs / '读取中断.pdf'
        shutil.copyfile(self.base / 'scan.pdf', pdf)
        (self.docs / '普通.txt').write_text('测试合同')

        def interrupted(data, seconds, start=1):
            yield {'page': 1, 'text': '测试合同', 'ocr': True, 'partial': False}, 3
            yield {'page': 2, 'text': '测试合同', 'ocr': True, 'partial': False}, 3
            raise subprocess.TimeoutExpired('reader', 4)

        for mode in ('content', 'count'):
            with self.subTest(mode=mode), patch.object(document_reader, 'stream_pdf', interrupted):
                got = c._Search({'pattern': '测试合同', 'output_mode': mode}).run((self.docs,))
                self.assertEqual((got['pdf_pages_scanned'], got['pdf_pages_total']), (2, 3))
                self.assertEqual(got['total_count'], 3)
                self.assertEqual(got['incomplete_documents'], 1)
                self.assertTrue(got['truncated'])
                self.assertIn('warning', got)
                if mode == 'count':
                    self.assertEqual(got['counts'][str(pdf)], 2)
                else:
                    self.assertEqual([r['page'] for r in got['matches'] if 'page' in r], [1, 2])


if __name__ == '__main__':
    unittest.main()
