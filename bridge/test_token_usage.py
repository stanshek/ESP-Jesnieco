"""Synthetic Token Monitor iCloud snapshots. No access to the real sync directory."""
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch

import token_usage as usage


NOW = datetime(2026, 12, 14, 12, 7, tzinfo=usage.SHANGHAI)
WIRE = struct.Struct('<4sBBBB7Q3Q12s12s12sBB')


def utc(instant):
    return instant.astimezone(timezone.utc).isoformat().replace('+00:00', 'Z')


def filename(prefix, identity):
    return f'{prefix}-{hashlib.sha256(identity.encode()).hexdigest()}.json'


def device(identity, clients, *, at=NOW, revision=2, days=None):
    end = (at + timedelta(days=1)).replace(hour=0, minute=0, second=0)
    rows = [{'date': (at.date() - timedelta(days=n)).isoformat(), 'tokens': tokens}
            for n, tokens in (days or {}).items()]
    return {
        'schemaVersion': 1, 'kind': 'device', 'deviceId': identity,
        'revision': revision, 'updatedAt': utc(at),
        'record': {
            'deviceId': identity, 'hostname': 'private-machine',
            'updatedAt': utc(at), 'receivedAt': utc(at), 'syncUploadIntervalMs': 0,
            'periodWindows': {'timeZone': 'Asia/Shanghai',
                              'today': {'key': at.date().isoformat(), 'endsAt': utc(end)}},
            'today': {'totalTokens': sum(clients.values()), 'clients': clients},
            'historyAvailable': True,
            'history': {'dailyTotals': rows, 'summary': {'activeDaysComplete': True}},
        },
    }


class SyncReaderTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())) / 'sync-v1'
        self.devices = root / 'devices'
        self.deletions = root / 'deletions'
        self.devices.mkdir(parents=True)
        self.deletions.mkdir()
        self.reader = usage.SyncReader(root)

    def publish(self, doc):
        path = self.devices / filename('device', doc['deviceId'])
        path.write_text(json.dumps(doc))
        return path

    def delete_marker(self, writer, target, revision):
        doc = {'schemaVersion': 1, 'kind': 'device-deletions', 'writerId': writer,
               'revision': {'writerId': writer, 'counter': 1},
               'deletions': [{'targetDeviceId': target, 'targetDeviceRevision': revision}]}
        path = self.deletions / filename('writer', writer)
        path.write_text(json.dumps(doc))
        return path

    def read(self, now=NOW):
        raw = self.reader.read(now)
        self.assertNotIn(b'private', raw)
        frame = WIRE.unpack(raw)
        self.assertEqual(sum(frame[12:15]), frame[11])
        return frame

    def test_two_macs_day_alignment_rankings_and_conflict_copy(self):
        # Counts deliberately exceed 32 bits. The two stale same-day history
        # entries must not be counted on top of today's fresher live periods.
        first = device('first', {'codex': 2**33, 'hermes': 100}, at=NOW - timedelta(minutes=5),
                       days={7: 55, 6: 7, 3: 14, 0: 999})
        path = self.publish(first)
        conflict = path.with_name(path.stem + ' 2.json')
        conflict.write_text(json.dumps(device('first', {'codex': 999}, revision=1)))
        self.publish(device('second', {'codex': 36, 'hermes': 100, 'dsh': 8, 'claude': 4},
                            at=NOW - timedelta(minutes=1), days={6: 7, 2: 31, 0: 888}))
        frame = self.read()
        self.assertEqual(frame[:5], (b'TOK2', 0, 0, 12, 6))
        self.assertEqual(frame[5:12], (14, 0, 0, 14, 31, 0, 2**33 + 248))
        self.assertEqual(frame[12:15], (2**33 + 36, 200, 12))
        self.assertEqual([name.rstrip(b'\0') for name in frame[15:18]], [b'Codex', b'Hermes', b'Other'])
        self.assertEqual(frame[-2:], (2, 2))

    def test_real_file_wins_over_placeholder_and_daily_overrides_compact_history(self):
        first = device('first', {'codex': 9}, days={1: 22})
        first['record']['history']['daily'] = [{'date': '2026-12-13', 'tokens': 40}]
        path = self.publish(first)
        path.with_name('.' + path.name + '.icloud').write_text('placeholder')
        self.publish(device('second', {}))
        self.assertEqual(self.read()[10:12], (40, 9))
        path.rename(path.with_suffix('.offline'))
        frame = self.read()
        self.assertEqual(frame[-2:], (1, 2))
        self.assertEqual(frame[1], 1)

    def test_missing_history_and_failed_collection_preserve_known_totals(self):
        first = device('first', {'codex': 2}, days={2: 100})
        first['record']['history']['summary']['activeDaysComplete'] = False
        first['record']['clientHealth'] = {'clients': {'codex': {'collection': {'state': 'failed'}}}}
        self.publish(first)
        self.publish(device('second', {'hermes': 6}))
        frame = self.read()
        self.assertEqual(frame[1], 5)
        self.assertEqual(frame[9:12], (100, 0, 8))

    def test_zero_activity_is_a_valid_reading(self):
        self.publish(device('first', {}))
        self.publish(device('second', {'codex': 0}))
        frame = self.read()
        self.assertEqual(frame[1], 0)
        self.assertEqual(frame[5:15], (0,) * 10)
        self.assertEqual(frame[15:18], (bytes(12),) * 3)
        self.assertEqual(frame[-2:], (2, 2))

    def test_single_device_and_unknown_app_do_not_expose_identifiers(self):
        self.publish(device('only-one', {'codex': 10, 'private-app': 2}))
        frame = self.read()
        self.assertEqual(frame[-2:], (1, 1))
        self.assertTrue(frame[1] & 1)
        self.assertEqual(frame[11:15], (12, 10, 2, 0))
        self.assertEqual(frame[16].rstrip(b'\0'), b'Other')

    def test_expired_period_never_counts_as_today_but_history_survives(self):
        self.publish(device('old', {'codex': 91}, at=NOW - timedelta(days=1),
                            days={1: 11, 0: 91}))
        with self.assertRaises(ValueError):
            self.reader.read(NOW)
        self.publish(device('live', {'hermes': 23}, days={1: 12}))
        frame = self.read()
        self.assertEqual(frame[9:12], (11, 103, 23))
        self.assertEqual(frame[-2:], (1, 2))
        self.assertTrue(frame[1] & 1)
        with self.assertRaises(ValueError):
            self.reader.read(NOW + timedelta(days=1))

    def test_delayed_but_current_device_is_counted(self):
        self.publish(device('first', {'hermes': 40}))
        self.publish(device('second', {'codex': 3}, at=NOW - timedelta(minutes=90)))
        frame = self.read()
        self.assertEqual(frame[11], 43)
        self.assertEqual(frame[-2:], (2, 2))
        self.assertTrue(frame[1] & 2)

    def test_tool_warning_is_distinct_from_unavailable_device(self):
        first = device('first', {'codex': 2}, at=NOW - timedelta(minutes=15))
        first['record']['syncUploadIntervalMs'] = 600000
        first['record']['clientStatus'] = {'hermes': 'waiting', 'codex': 'active'}
        self.publish(first)
        self.publish(device('second', {'hermes': 10}))
        self.assertEqual(self.read()[1], 0)
        first['revision'] += 1
        first['record']['clientStatus']['hermes'] = 'missing'
        self.publish(first)
        frame = self.read()
        self.assertEqual(frame[1], 4)
        self.assertEqual(frame[11], 12)
        self.assertEqual(frame[-2:], (2, 2))

    def test_known_device_may_disappear_during_cloud_sync(self):
        self.publish(device('stable', {'codex': 13}))
        path = self.publish(device('transient', {'hermes': 18}))
        self.assertEqual(self.read()[-2:], (2, 2))
        path.rename(path.with_suffix('.pending'))
        frame = self.read()
        self.assertEqual(frame[11], 13)
        self.assertEqual(frame[-2:], (1, 2))
        self.assertTrue(frame[1] & 1)

    def test_symlink_does_not_import_a_snapshot_from_another_location(self):
        real = self.publish(device('linked', {'codex': 91}))
        moved = real.rename(self.devices.parent / 'external.json')
        real.symlink_to(moved)
        with self.assertRaises(ValueError):
            self.reader.read(NOW)

    def test_no_history_is_not_proof_of_zero_history(self):
        incomplete = device('first', {'codex': 10})
        incomplete['record'].update(history=None, historyAvailable=False)
        self.publish(incomplete)
        self.publish(device('second', {'hermes': 9}, days={2: 28}))
        frame = self.read()
        self.assertTrue(frame[1] & 1)
        self.assertEqual(frame[9:12], (28, 0, 19))

    def test_unattributed_tokens_keep_total_and_mark_partial(self):
        incomplete = device('first', {'codex': 10})
        incomplete['record']['today']['totalTokens'] = 15
        self.publish(incomplete)
        self.publish(device('second', {'hermes': 9}))
        frame = self.read()
        self.assertTrue(frame[1] & 1)
        self.assertEqual(frame[11:15], (24, 10, 9, 5))
        self.assertEqual(frame[17].rstrip(b'\0'), b'Other')

    def test_bad_documents_do_not_inflate_or_hide_partial_results(self):
        self.publish(device('live', {'codex': 7}))
        (self.devices / 'not-a-device.json').write_text('broken')
        (self.devices / filename('device', 'damaged')).write_text('broken')
        wrong = device('outer', {'hermes': 99})
        wrong['record']['deviceId'] = 'inner'
        self.publish(wrong)
        wrong_path = self.devices / filename('device', 'filename')
        wrong_path.write_text(json.dumps(device('different', {'hermes': 99})))
        frame = self.read()
        self.assertEqual(frame[11], 7)
        self.assertEqual(frame[-2:], (1, 4))
        self.assertTrue(frame[1] & 1)

    def test_invalid_and_missing_data_never_return_a_zero_frame(self):
        with self.assertRaises(ValueError):
            self.reader.read(NOW)
        for n in (-1, True, 0.5, 2**64):
            with self.subTest(count=n):
                record = device('invalid', {'codex': n})
                record['record']['today']['totalTokens'] = n
                self.publish(record)
                with self.assertRaises(ValueError):
                    self.reader.read(NOW)

    def test_revision_rollback_does_not_replace_newer_totals(self):
        self.publish(device('stable', {'codex': 13}))
        self.publish(device('transient', {'hermes': 18}, revision=20))
        self.assertEqual(self.read()[11], 31)
        self.publish(device('transient', {'hermes': 99}, revision=19))
        frame = self.read()
        self.assertIn(frame[11], (13, 31))
        self.assertTrue(frame[1] & 3)

    def test_retirement_uses_highest_target_revision_and_allows_newer_record(self):
        self.publish(device('live', {'codex': 3}))
        self.publish(device('former', {'hermes': 80}, revision=3, days={2: 45}))
        self.delete_marker('a', 'former', 3)
        self.delete_marker('b', 'former', 1)
        frame = self.read()
        self.assertEqual(frame[-2:], (1, 1))
        self.assertEqual(frame[9:12], (0, 0, 3))
        self.publish(device('former', {'hermes': 30}, revision=4))
        frame = self.read()
        self.assertEqual(frame[-2:], (2, 2))
        self.assertEqual(frame[11], 33)

    def test_missing_or_invalid_deletion_ledger_cannot_restore_retired_usage(self):
        self.publish(device('retired', {'hermes': 99}))
        path = self.delete_marker('a', 'retired', 2)
        path.write_text('broken')
        with self.assertRaises((OSError, ValueError)):
            self.reader.read(NOW)
        self.deletions.rename(self.deletions.with_name('not-yet-synced'))
        with self.assertRaises((OSError, ValueError)):
            self.reader.read(NOW)


class CacheTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.clock = self.enterContext(patch.object(usage, '_now', return_value=NOW))
        self.preview = Path(self.enterContext(tempfile.TemporaryDirectory())) / 'preview'
        self.cache = usage.UsageCache(Path('/fixture'), preview=self.preview)
        self.addAsyncCleanup(self.cache.close)
        self.raw = WIRE.pack(b'TOK2', 1, 0, 12, 7, *(0,) * 10, b'', b'', b'', 1, 1)
        self.scan = self.enterContext(patch.object(self.cache.reader, 'read', return_value=self.raw))

    async def test_cold_poll_shares_one_background_read_then_serves_cache(self):
        for _ in range(5):
            self.assertEqual(self.cache.read(), (202, b''))
        await self.cache.task
        self.assertEqual(self.cache.read(), (200, self.raw))
        self.scan.assert_called_once()

    async def test_local_files_can_complete_on_the_first_request(self):
        self.assertEqual(await self.cache.get(), (200, self.raw))
        self.assertEqual(await self.cache.get(), (200, self.raw))
        self.scan.assert_called_once()

    async def test_unavailable_sources_do_not_become_zero(self):
        self.scan.side_effect = ValueError
        self.assertEqual(self.cache.read(), (202, b''))
        await self.cache.task
        self.assertEqual(self.cache.read(), (503, b''))
        self.scan.assert_called_once()

    async def test_slow_cloud_does_not_spin_forever_and_recovers(self):
        self.assertEqual(self.cache.read(), (202, b''))
        task = self.cache.task
        self.cache.pending_until = 0
        self.assertEqual(self.cache.read(), (503, b''))
        usage._save_preview(self.preview, NOW, self.raw)
        delayed = self.raw[:4] + b'\x03' + self.raw[5:]
        self.assertEqual(self.cache.read(), (200, delayed))
        self.assertIs(task, self.cache.task)
        await task
        self.assertEqual(self.cache.read(), (200, self.raw))
        self.clock.return_value += timedelta(minutes=1)
        self.scan.side_effect = PermissionError
        self.assertEqual(await self.cache.get(), (503, b''))

    async def test_permission_wait_can_only_use_an_intact_dated_private_preview(self):
        usage._save_preview(self.preview, NOW, self.raw)
        self.scan.side_effect = PermissionError
        self.assertEqual(await self.cache.get(), (200, self.raw[:4] + b'\x03' + self.raw[5:]))
        self.assertEqual(self.preview.stat().st_mode & 0o777, 0o600)
        self.clock.return_value += timedelta(days=7)
        self.assertEqual(self.cache.read(), (503, b''))
        self.clock.return_value = NOW
        self.preview.chmod(0o644)
        self.assertEqual(self.cache.read(), (503, b''))
        self.preview.chmod(0o600)
        self.preview.write_bytes(self.preview.read_bytes()[:-1] + b'\x05')
        self.assertEqual(self.cache.read(), (503, b''))

    async def test_preview_does_not_override_known_missing_data(self):
        usage._save_preview(self.preview, NOW, self.raw)
        self.scan.side_effect = ValueError
        self.assertEqual(await self.cache.get(), (503, b''))

    async def test_cache_never_relabels_yesterday_as_today(self):
        self.assertEqual(self.cache.read(), (202, b''))
        await self.cache.task
        self.assertEqual(self.cache.read(), (200, self.raw))
        self.clock.return_value += timedelta(days=1)
        self.scan.side_effect = OSError
        self.assertEqual(self.cache.read(), (202, b''))
        await self.cache.task
        self.assertEqual(self.cache.read(), (503, b''))

    async def test_snapshot_reloads_after_freshness_interval(self):
        self.assertEqual(self.cache.read(), (202, b''))
        await self.cache.task
        self.clock.return_value += timedelta(seconds=usage.FRESH_SECONDS)
        self.scan.return_value = self.raw[:4] + b'\x03' + self.raw[5:]
        self.assertEqual(self.cache.read(), (202, b''))
        await self.cache.task
        self.assertEqual(self.cache.read(), (200, self.scan.return_value))
        self.assertEqual(self.scan.call_count, 2)


if __name__ == '__main__':
    unittest.main()
