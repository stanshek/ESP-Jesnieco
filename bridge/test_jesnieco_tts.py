"""Exercise the private speech channel with no model, device or real conversation."""
from pathlib import Path
import socket
import struct
import threading
import time
import unittest
from unittest.mock import Mock, patch

from jesnieco_tts import Speech
from tts_worker import serve


class SpeechTests(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.speech = Speech(Path('test-only'), 640, timeout=1)
        self.addCleanup(self.speech.close)

    def attach(self, target):
        parent, child = socket.socketpair()
        self.speech.sock = parent
        self.speech.proc = Mock()
        self.speech.proc.poll.return_value = None

        def run():
            with child:
                target(child)
        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 1)
        self.addCleanup(self.speech.close)

    def test_worker_reuse_chinese_filter_and_no_disk_or_model(self):
        def synth(text):
            self.calls.append(text)
            return struct.pack('<h', len(self.calls)) * 64
        self.attach(lambda child: serve(child, synth))
        self.assertEqual(self.speech('[[tag]] **你好**'), b'\x01\x00' * 64)
        self.assertEqual(self.speech('请继续。'), b'\x02\x00' * 64)
        self.assertEqual(self.calls, ['你好', '请继续。'])

    def test_empty_invalid_or_missing_model_leaves_text_only(self):
        with patch('jesnieco_tts.subprocess.Popen', side_effect=FileNotFoundError) as start:
            for invalid in ('', '#\x00', '很' * 83):
                self.assertFalse(self.speech(invalid))
            start.assert_not_called()
            self.speech.warm()
            self.assertFalse(self.speech('第一段'))
            self.assertIsNone(self.speech.sock)
            self.assertNotIn('第一段', str(start.call_args))
            self.assertEqual(start.call_args.kwargs['env']['HF_HUB_OFFLINE'], '1')

    def test_bad_frame_or_eof_discards_connection(self):
        for output in (b'', b'\0\0', struct.pack('!I', 641), struct.pack('!I', 4)+b'a',
                       struct.pack('!I', 3)+b'abc', struct.pack('!I', 642)):
            def respond(sock):
                sock.recv(1000)
                sock.sendall(output)
            self.attach(respond)
            self.assertFalse(self.speech('网络测试'))
            self.assertIsNone(self.speech.sock)

    def test_timeout_discards_late_audio_and_restarts_cleanly(self):
        self.speech.timeout = 0.04
        self.attach(lambda sock: time.sleep(0.12))
        proc = self.speech.proc
        self.assertFalse(self.speech('旧会话'))
        proc.kill.assert_called_once()
        self.assertIsNone(self.speech.sock)
        self.speech.timeout = 1
        self.attach(lambda sock: serve(sock, lambda text: b'OK'))
        self.assertEqual(self.speech('新会话'), b'OK')

    def test_worker_refuses_oversized_frames(self):
        synth = Mock()
        self.attach(lambda sock: serve(sock, synth))
        self.speech.sock.settimeout(1)
        self.speech.sock.sendall(struct.pack('!I', 10000000))
        self.assertEqual(self.speech.sock.recv(1), b'')
        synth.assert_not_called()


class LocalReferenceTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        import wave
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.text = self.root / 'reference.txt'
        self.wav = self.root / 'reference.wav'
        self.text.write_text('示例文本。')
        with wave.open(str(self.wav), 'wb') as stream:
            stream.setparams((1, 2, 24000, 0, 'NONE', ''))
            stream.writeframes(bytes(480))
        self.text.chmod(0o600)
        self.wav.chmod(0o600)

    def test_private_reference_pins_transcript_and_wave(self):
        import json
        from tts_worker import reference_files, verified_reference
        hashes = reference_files(self.root)[2]
        manifest = self.root / 'manifest.json'
        manifest.write_text(json.dumps({'sha256': hashes}))
        manifest.chmod(0o600)
        self.assertEqual(verified_reference(self.root), (self.wav, '示例文本。'))
        for item in (self.text, self.wav):
            original = item.read_bytes()
            item.write_bytes(original + b'!')
            with self.assertRaises(ValueError):
                verified_reference(self.root)
            item.write_bytes(original)
        manifest.chmod(0o644)
        with self.assertRaises(PermissionError):
            verified_reference(self.root)

    def test_rejects_empty_text_truncation_and_wrong_format(self):
        import wave
        from tts_worker import reference_files
        self.text.write_text('   ')
        with self.assertRaises(ValueError):
            reference_files(self.root)
        self.text.write_text('测试')
        self.wav.write_bytes(self.wav.read_bytes()[:-2])
        with self.assertRaises(ValueError):
            reference_files(self.root)
        for channels, bits, rate in [(2, 2, 24000), (1, 1, 24000), (1, 2, 16000)]:
            with wave.open(str(self.wav), 'wb') as stream:
                stream.setparams((channels, bits, rate, 0, 'NONE', ''))
                stream.writeframes(bytes(480))
            with self.assertRaises(ValueError):
                reference_files(self.root)

    def test_provisioning_seals_only_after_successful_smoke(self):
        import importlib.util
        from tts_worker import verified_reference
        script = Path(__file__).resolve().parents[1] / 'scripts/prepare_voice.py'
        spec = importlib.util.spec_from_file_location('prepare_voice', script)
        prep = importlib.util.module_from_spec(spec)
        import sys
        with patch.object(sys, 'path', sys.path.copy()):
            spec.loader.exec_module(prep)
        for directory in ['env', 'env/bin', 'model']:
            (self.root / directory).mkdir(mode=0o700)
        for name in ['env/bin/python', 'model/test']:
            target = self.root / name
            target.write_bytes(b'fixture')
            target.chmod(0o600)
        metadata = (self.root / 'env', [], {'python': 'fixture'})
        with patch.object(prep, 'metadata', return_value=metadata), \
             patch.object(prep.subprocess, 'run') as smoke:
            with self.assertRaises(RuntimeError):
                prep.verify(self.root, True)
            smoke.assert_not_called()
            with patch.object(prep, 'PINNED', {'model/test': prep.digest(self.root / 'model/test')}):
                smoke.side_effect = RuntimeError
                with self.assertRaises(RuntimeError):
                    prep.verify(self.root, True)
                self.assertFalse((self.root / 'manifest.json').exists())
                smoke.side_effect = None
                prep.verify(self.root, True)
                (self.root / 'manifest.json').chmod(0o600)
                self.assertEqual(verified_reference(self.root)[1], '示例文本。')
                prep.verify(self.root, False)
                self.text.write_text('修改')
                with self.assertRaises(RuntimeError):
                    prep.verify(self.root, False)
                self.assertEqual(smoke.call_count, 3)
