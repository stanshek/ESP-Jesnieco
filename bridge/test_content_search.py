"""Only synthetic data under an isolated HOME may reach the search worker."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import content_search as c


class ContentSearchTests(unittest.TestCase):
    def setUp(self):
        space = tempfile.TemporaryDirectory()
        self.addCleanup(space.cleanup)
        self.home = Path(space.name).resolve()
        home = patch.dict(os.environ, HOME=str(self.home))
        home.start()
        self.addCleanup(home.stop)
        self.roots = [self.home / sub for sub in c._ROOTS]
        for root in self.roots:
            root.mkdir(parents=True)
        self.docs = self.home / 'Documents'

    def query(self, **args):
        result = json.loads(c.search({'pattern': '样例', **args}))
        self.assertNotIn('error', result)
        return result

    def test_default_scope_and_hermes_shapes(self):
        for root in self.roots:
            (root / 'test.md').write_text('标题\n样例\n样例二\n')
        (self.home / 'elsewhere.md').write_text('样例')
        for raw in (None, '', '.', '~', str(self.home), '$HOME'):
            with self.subTest(raw=raw):
                got = self.query(**({} if raw is None else {'path': raw}))
                self.assertEqual(got['total_count'], len(self.roots) * 2)
                self.assertEqual({Path(row['path']).parent for row in got['matches']}, set(self.roots))
        got = self.query(path='~/Documents/test.md', target='content', limit=50, offset=0, context=1,
                         order='discovery', file_glob='**/*.md', output_mode='content')
        self.assertEqual([m['line'] for m in got['matches']], [1, 2, 3])
        self.assertEqual(got['matches'][0]['content'], '标题')
        self.assertEqual(self.query(path=str(self.docs), output_mode='count')['counts'],
                         {str(self.docs / 'test.md'): 2})
        self.assertEqual(self.query(path='~/Documents', output_mode='files_only')['files'],
                         [str(self.docs / 'test.md')])

    def test_alternation_pagination_and_subdirectory(self):
        directory = self.docs / 'Project 1'
        directory.mkdir()
        (directory / 'test.py').write_text('hello\nHELLO\n中文\n')
        (directory / 'other.md').write_text('hello')
        got = self.query(pattern='(?i)hello|中文', file_glob='*.py', path=str(directory), offset=1, limit=1)
        self.assertEqual([m['line'] for m in got['matches']], [2])
        self.assertTrue(got['truncated'])
        self.assertTrue(got['total_count_is_lower_bound'])

    def test_unsupported_requires_confirmation(self):
        bad = [{'path': p} for p in ('/etc', '//remote/share', '~other/Documents', '~/Documents2',
               '~/Documents/../Downloads', '~/Documents/.ssh', '~/Documents/备份/密码.txt',
               '~/Desktop/.env', '~/Downloads/credentials.json', '~/Library', 'file:///a', 1)]
        bad += [{'pattern': p} for p in ('', ' ', '.*', r'\b', 'a|', '(x+)+', 'a\nb', 'a'*170, 'api_key', 1, None)]
        bad += [{'file_glob': g} for g in ('../*', '.env*', '*token*', 'a/../b', '**/*/*.txt', 42)]
        bad += [{'target': 'files'}, {'limit': True}, {'limit': 1000}, {'offset': -1}, {'context': 100},
                {'order': 'modified'}, {'output_mode': 'unfiltered'}, {'follow': True}, {'device': 'agent'}]
        with patch.object(c.subprocess, 'run', side_effect=AssertionError):
            for arg in bad:
                with self.subTest(arg=arg):
                    request = {'pattern': '样例', **arg}
                    self.assertFalse(c.can_search(request))
                    self.assertIn('error', json.loads(c.search(request)))

    def test_omit_hidden_binary_credentials_and_secret_context(self):
        for name in ('passwords.md', '.config/visible.md', '.env.txt', 'secret/data.txt',
                     'token.json', '密钥.txt', 'normal.bin', 'id_rsa.txt', 'node_modules/main.js'):
            p = self.docs / name
            p.parent.mkdir(exist_ok=True)
            p.write_text('样例')
        (self.docs / 'binary.md').write_bytes('样例'.encode()+b'\0')
        (self.docs / 'binary.txt').write_bytes('样例'.encode()+b'\xff')
        (self.docs / 'notes.md').write_text('样例 password=demo\n样例\napi_key=demo\n')
        (self.docs / 'bundle.md').write_text('-----BEGIN PRIVATE KEY-----\n样例\n')
        got = self.query(context=2)
        self.assertEqual(got['matches'], [{'path': str(self.docs / 'notes.md'), 'line': 2, 'content': '样例'}])

    def test_symlinks_hardlinks_and_fifo_are_never_read(self):
        outside = self.home / 'outside'
        outside.mkdir()
        target = outside / 'sample.md'
        target.write_text('样例')
        link = self.docs / 'link'
        args = dict(pattern='样例', path=str(link / 'sample.md'))
        self.assertTrue(c.can_search(args))
        link.symlink_to(outside, target_is_directory=True)
        (self.docs / 'file.txt').symlink_to(target)
        os.link(target, self.docs / 'hardlink.txt')
        os.mkfifo(self.docs / 'pipe.txt')
        self.assertTrue(c.can_search(args))
        self.assertEqual(self.query(**args)['total_count'], 0)
        self.assertEqual(self.query()['total_count'], 0)
        self.assertEqual(self.query(path='~/Documents/file.txt')['total_count'], 0)

    def test_swapped_file_not_followed(self):
        path = self.docs / 'before.txt'
        path.write_text('nothing')
        outside = self.home / 'outside.txt'
        outside.write_text('样例')
        original = os.open

        def swap(name, flags, **kwargs):
            if name == path.name:
                path.unlink()
                path.symlink_to(outside)
            return original(name, flags, **kwargs)

        with patch.object(os, 'open', swap):
            result = c._Search({'pattern': '样例'}).run((path,))
        self.assertEqual(result['total_count'], 0)
        self.assertTrue(result['truncated'])

    def test_limits_and_timeout(self):
        (self.docs / 'late.txt').write_text('文' * 500 + '样例')
        self.assertIn('样例', self.query()['matches'][0]['content'])
        (self.docs / 'large.txt').write_bytes(b'a' * c._FILE_BYTES + b'abc')
        self.assertTrue(self.query(pattern='abc')['truncated'])
        (self.docs / 'hits.md').write_text(('样例' + '文' * 400 + '\n') * 100)
        got = self.query()
        self.assertTrue(got['truncated'])
        self.assertLessEqual(len(json.dumps(got, ensure_ascii=False).encode()), c._REPLY_BYTES)
        for key in ('_ROOT_BYTES', '_ENTRIES', '_SECONDS'):
            with self.subTest(key=key), patch.object(c, key, 0):
                got = c._Search({'pattern': '样例'}).run((self.docs,))
                self.assertTrue(got['truncated'])
                self.assertEqual(got['total_count'], 0)
        with patch.object(c.subprocess, 'run', side_effect=subprocess.TimeoutExpired('worker', 5)) as runner:
            self.assertIn('error', json.loads(c.search({'pattern': '样例'})))
            self.assertNotIn('样例', str(runner.call_args.args))
            self.assertEqual(runner.call_args.kwargs['env'], {'HOME': str(self.home)})
            self.assertFalse(runner.call_args.kwargs.get('shell'))


if __name__ == '__main__':
    unittest.main()
