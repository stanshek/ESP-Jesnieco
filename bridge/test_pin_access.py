"""Only generated credentials and private temporary directories are used."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import secrets
import stat
import tempfile
import unittest
from unittest.mock import patch

import pin_access as p


def _fast(pin, salt):
    # Speed up backoff/race tests. Other tests exercise the production KDF.
    return hashlib.sha256(salt + pin).hexdigest()


class PinAccessTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.state = self.home / 'state'
        self.state.mkdir(mode=0o700)
        self.record = self.state / 'pin-access.json'
        self.gate = p.PinAccess(self.state)
        self.pin = f"0{secrets.randbelow(100000):05d}".encode('ascii')
        self.wrong = b'1' + self.pin[1:]
        self.addCleanup(self.gate.close)

    def enroll(self):
        self.assertTrue(self.gate.arm())
        status, token = self.gate.unlock(self.pin, enroll=True)
        self.assertEqual(status, 200)
        self.assertTrue(self.gate.valid(token))
        return token

    def test_enrollment_requires_local_arm_and_expires(self):
        self.assertEqual(self.gate.status(), 403)
        self.assertEqual(self.gate.unlock(self.pin, True), (403, ''))
        self.assertFalse(self.record.exists())
        with patch.object(p.time, 'time', return_value=5000) as clock:
            self.assertTrue(p.PinAccess(self.state).arm())
            self.assertEqual(self.gate.status(), 201)
            self.assertEqual(self.gate.unlock(self.pin), (409, ''))
            clock.return_value += 599
            self.assertEqual(self.gate.status(), 201)
            clock.return_value += 1
            self.assertEqual(self.gate.status(), 403)
            self.assertEqual(self.gate.unlock(self.pin, True), (403, ''))
            clock.return_value -= 601
            self.assertEqual(self.gate.status(), 403)

    def test_enrollment_is_one_time_and_only_stores_a_salted_verifier(self):
        with patch.object(p.hashlib, 'scrypt', wraps=hashlib.scrypt) as scrypt:
            token = self.enroll()
            self.assertEqual(scrypt.call_count, 1)
            self.assertEqual(scrypt.call_args.kwargs['n'], 2**17)
        self.assertEqual(self.gate.status(), 200)
        self.assertTrue(p._TOKEN.fullmatch(token))
        self.assertEqual(stat.S_IMODE(self.record.stat().st_mode), 0o600)
        saved = json.loads(self.record.read_bytes())
        self.assertEqual(set(saved), {'version', 'salt', 'digest', 'until', 'failures'})
        self.assertEqual(len(bytes.fromhex(saved['salt'])), 16)
        self.assertEqual(len(bytes.fromhex(saved['digest'])), 32)
        self.assertNotIn(token, self.record.read_text())
        self.assertFalse(p.PinAccess(self.state).arm())
        self.assertEqual(self.gate.unlock(self.wrong, True), (409, ''))
        self.assertEqual(json.loads(self.record.read_bytes()), saved)
        self.assertEqual(self.gate.unlock(self.wrong), (401, ''))
        other = self.home / 'other'
        other.mkdir(mode=0o700)
        second = p.PinAccess(other)
        self.assertTrue(second.arm())
        self.assertEqual(second.unlock(self.pin, True)[0], 200)
        record2 = json.loads((other / self.record.name).read_bytes())
        self.assertNotEqual(saved['salt'], record2['salt'])
        self.assertNotEqual(saved['digest'], record2['digest'])

    def test_only_six_ascii_digits_accepted(self):
        self.assertTrue(self.gate.arm())
        with patch.object(p.hashlib, 'scrypt', side_effect=AssertionError):
            for value in (None, True, 123456, '123456', b'12345', b'1234567', b'123456\n',
                          b'12\x00456', b'01234 ', b'abc123', '１２３４５６'.encode()):
                self.assertEqual(self.gate.unlock(value, True), (401, ''))
            self.assertEqual(self.gate.unlock(self.pin, 'true'), (401, ''))
        self.assertEqual(self.gate.status(), 201)
        self.assertFalse(self.gate.active())

    def test_new_sessions_replace_tokens_restart_forgets_tokens(self):
        first = self.enroll()
        before = self.gate.generation
        status, second = self.gate.unlock(self.pin)
        self.assertEqual(status, 200)
        self.assertNotEqual(first, second)
        self.assertGreater(self.gate.generation, before)
        for invalid in ('', None, first, first.encode(), '１２' * 32, 'f' * 63, second + '\n'):
            self.assertFalse(self.gate.valid(invalid, touch=True))
            self.assertFalse(self.gate.lock(invalid))
        self.assertTrue(self.gate.active())
        self.assertTrue(self.gate.lock(second))
        self.assertFalse(self.gate.lock(second))
        self.assertFalse(self.gate.active())
        status, third = self.gate.unlock(self.pin)
        self.assertEqual(status, 200)
        previous = self.gate.generation
        self.gate.close()
        self.assertGreater(self.gate.generation, previous)
        self.assertFalse(self.gate.valid(third))
        refreshed = p.PinAccess(self.state)
        self.assertFalse(refreshed.valid(third))
        self.assertFalse(refreshed.active())
        self.assertEqual(refreshed.status(), 200)
        self.assertEqual(refreshed.unlock(self.pin)[0], 200)

    def test_idle_timeout_touch_and_sleep(self):
        with (patch.object(p, '_derive', _fast),
              patch.object(p.time, 'monotonic', return_value=3) as steady,
              patch.object(p.time, 'time', return_value=5000) as wall):
            token = self.enroll()
            generation = self.gate.generation
            steady.return_value += 899
            self.assertTrue(self.gate.valid(token, touch=True))
            steady.return_value += 899
            self.assertTrue(self.gate.valid(token))
            self.assertFalse(self.gate.valid('a' * 63, touch=True))
            steady.return_value += 1
            self.assertFalse(self.gate.active())
            self.assertEqual(self.gate.generation, generation + 1)
            self.assertFalse(self.gate.valid(token, touch=True))
            self.assertEqual(self.gate.generation, generation + 1)
            token = self.gate.unlock(self.pin)[1]
            wall.return_value += 900
            self.assertFalse(self.gate.valid(token))

    def test_backoff_persists_and_success_clears_it(self):
        with (patch.object(p, '_derive', _fast),
              patch.object(p.time, 'time', return_value=5000) as wall):
            self.enroll()
            self.gate.close()
            for _ in range(4):
                self.assertEqual(p.PinAccess(self.state).unlock(self.wrong), (401, ''))
            for delay in (60, 120, 240, 480, 900, 900):
                gate = p.PinAccess(self.state)
                self.assertEqual(gate.unlock(self.wrong), (429, ''))
                self.assertFalse(gate.arm())
                wall.return_value += delay - 1
                with patch.object(p, '_derive', side_effect=AssertionError):
                    self.assertEqual(p.PinAccess(self.state).unlock(self.pin), (429, ''))
                wall.return_value += 1
            self.assertEqual(self.gate.unlock(self.pin)[0], 200)
            self.assertEqual(p.PinAccess(self.state).unlock(self.wrong), (401, ''))
            self.assertEqual(json.loads(self.record.read_bytes())['failures'], 1)

    def test_concurrent_enrollment_and_failures(self):
        with patch.object(p, '_derive', _fast), ThreadPoolExecutor(max_workers=8) as threads:
            self.assertTrue(self.gate.arm())
            entrants = [p.PinAccess(self.state) for _ in range(8)]
            attempts = list(threads.map(lambda gate: gate.unlock(self.pin, True)[0], entrants))
            self.assertCountEqual(attempts, [200] + [409] * 7)
            attempts = list(threads.map(lambda gate: gate.unlock(self.wrong)[0], entrants))
            self.assertCountEqual(attempts, [401] * 4 + [429] * 4)
            self.assertEqual(json.loads(self.record.read_bytes())['failures'], 5)

    def test_corrupt_or_insecure_record_fails_closed(self):
        for raw in (b'{', b'{}', b'[]', b'{"version":1,"until":NaN,"armed":true}', b'0' * 1025):
            self.record.write_bytes(raw)
            self.record.chmod(0o600)
            self.assertEqual(self.gate.status(), 403)
            self.assertFalse(self.gate.arm())
            self.assertEqual(self.gate.unlock(self.pin, True), (403, ''))
            self.assertEqual(self.record.read_bytes(), raw)
        self.record.chmod(0o644)
        self.assertFalse(self.gate.arm())
        self.state.chmod(0o755)
        self.assertFalse(self.gate.arm())

    def test_links_and_special_files_rejected(self):
        outside = self.home / 'outside'
        outside.write_bytes(b'fixture')
        outside.chmod(0o600)
        self.record.symlink_to(outside)
        self.assertFalse(self.gate.arm())
        self.assertEqual(self.gate.status(), 403)
        self.assertEqual(self.gate.unlock(self.pin, True), (403, ''))
        self.assertEqual(outside.read_bytes(), b'fixture')
        self.record.unlink()
        os.link(outside, self.record)
        self.assertFalse(self.gate.arm())
        self.record.unlink()
        os.mkfifo(self.record, 0o600)
        self.assertFalse(self.gate.arm())
        self.record.unlink()
        (self.home / 'link').symlink_to(self.state, target_is_directory=True)
        self.assertFalse(p.PinAccess(self.home / 'link').arm())
        (self.home / 'parent').symlink_to(self.home, target_is_directory=True)
        self.assertFalse(p.PinAccess(self.home / 'parent' / 'state').arm())
        self.assertFalse(self.record.exists())

    def test_write_failure_does_not_issue_a_session_or_corrupt_record(self):
        self.assertTrue(self.gate.arm())
        before = self.record.read_bytes()
        with patch.object(p, '_derive', _fast), patch.object(os, 'replace', side_effect=OSError):
            self.assertEqual(self.gate.unlock(self.pin, True), (403, ''))
        self.assertFalse(self.gate.active())
        self.assertEqual(self.record.read_bytes(), before)
        self.assertEqual(list(self.state.iterdir()), [self.record])


if __name__ == '__main__':
    unittest.main()
