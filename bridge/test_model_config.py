"""No live model, personal HOME or credentials are needed."""
import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import camera_text
import model_config
import voice_server


class ModelConfigTests(unittest.TestCase):
    def setUp(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, HOME=str(home)))
        self.settings = home / 'Library/Application Support/Jesnieco Voice/models.json'
        self.key = home / '.omlx/agent-api-key'
        self.settings.parent.mkdir(mode=0o700, parents=True)
        self.key.parent.mkdir(mode=0o700)

    def write(self, data):
        self.settings.write_text(data)
        self.settings.chmod(0o600)

    def test_missing_config_uses_local_aliases(self):
        self.assertEqual(model_config.load_models(), {'asr': 'local-asr', 'vision': 'local-vision'})
        self.assertEqual(model_config.BASE, 'http://127.0.0.1:8000/v1')

    def test_config_reaches_all_consumers_without_reading_key(self):
        self.write('{"asr":"Org/Speech_1.0","vision":"Photo--chat"}')
        script = (
            'import voice_server, camera_text, hermes_core, owner_runtime; '
            'assert voice_server.ASR == "Org/Speech_1.0"; '
            'assert camera_text.MODEL == hermes_core.MODEL == "Photo--chat"; '
            'assert owner_runtime.LOCAL_TOKEN is voice_server.LOCAL_TOKEN'
        )
        subprocess.run([sys.executable, '-B', '-c', script], cwd=Path(__file__).resolve().parent,
                       check=True, timeout=15)

    def test_unknown_duplicate_missing_malformed_settings_rejected(self):
        for data in ('[]', '{}', 'null', '{', '{"asr":"a"}',
                     '{"asr":"a","vision":"v","base_url":"https://example.invalid"}',
                     '{"asr":"a","vision":"v","vision":"v"}'):
            with self.subTest(data=data), self.assertRaises(ValueError):
                self.write(data)
                model_config.load_models()

    def test_invalid_model_ids_rejected(self):
        for value in (None, 0, True, [], {}, 'a' * 129, ' ', 'x\n', 'x y', 'file:///a',
                      'http://example.invalid', '/model', 'a/b/c', 'a/../b', 'a..b',
                      'one?two', 'u:p@host', 'x\\user', 'x|cat', '-flag', 'a//b', 'x%20b'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.write(json.dumps({'asr': value, 'vision': 'ok'}))
                model_config.load_models()

    def test_bad_permissions_symlinks_and_oversize_rejected(self):
        self.write('{"asr":"a","vision":"v"}')
        self.settings.chmod(0o644)
        with self.assertRaises(PermissionError):
            model_config.load_models()
        self.write(' ' * 4097 + '{"asr":"a","vision":"v"}')
        with self.assertRaises(ValueError):
            model_config.load_models()
        self.settings.rename(self.key)
        self.settings.symlink_to(self.key)
        with self.assertRaises(OSError):
            model_config.load_models()

    def test_private_key_is_checked_on_each_use(self):
        read = model_config.LOCAL_TOKEN.read_text
        self.key.write_text('demo-only\n')
        self.key.chmod(0o600)
        self.assertEqual(read(), 'demo-only')
        self.key.chmod(0o644)
        with self.assertRaises(PermissionError):
            read()
        self.key.chmod(0o600)
        for value in ('', 'fake\nX:1', 'bad key', 'x' * 4097):
            self.key.write_text(value)
            with self.assertRaises(ValueError):
                read()
        self.key.rename(self.settings)
        self.key.symlink_to(self.settings)
        with self.assertRaises(OSError):
            read()

    def test_bad_endpoint_rejected_before_reading_credentials(self):
        route = 'chat/completions'
        for host in ('example.invalid', '127.0.0.1@example.invalid', '127.0.0.1.evil.invalid',
                     '127.0.0.1:1#', '127.0.0.1:1?', '127.0.0.1\n', '127.0.0.1:65536'):
            with self.subTest(host=host), self.assertRaises(ValueError):
                model_config.local_url(f'http://{host}:8000/v1/{route}', route)
        with self.assertRaises(ValueError):
            model_config.local_url('http://127.0.0.1:65536/v1/' + route, route)
        url = 'http://example.invalid:8000/v1/'
        with patch.object(model_config.LOCAL_TOKEN, 'read_text') as read:
            with patch.object(voice_server, 'STT_URL', url + 'audio/transcriptions'):
                with self.assertRaises(ValueError):
                    asyncio.run(voice_server.transcribe(b'\x00\x00'))
            with patch.object(camera_text, 'MODEL_URL', url + route), \
                    patch.object(camera_text, '_upright', return_value=b'test'):
                with self.assertRaises(ValueError):
                    asyncio.run(camera_text.analyze(b'photo', lambda: True))
            read.assert_not_called()
