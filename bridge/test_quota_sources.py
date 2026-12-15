"""Synthetic sync-v1 quota documents. No account or device access."""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import quota_sources as quota

NOW = 1797298900


def utc(delta=0):
    return datetime.fromtimestamp(NOW + delta, timezone.utc).isoformat().replace('+00:00', 'Z')


def window(minutes=10080, left=65, *, seconds=None, **extra):
    return dict(windowMinutes=minutes, remainingPercent=left, showMeter=True,
                resetsAt=utc(minutes * 30 if seconds is None else seconds), **extra)


def provider(name, *windows, age=10, account='private-account', **data):
    return {'provider': name, 'status': 'ok', 'accountKey': account,
            'accountEmail': 'private-email', 'sourceDetail': 'private-label',
            'updatedAt': utc(-age), 'windows': windows, **data}


def filename(prefix, identity):
    return f'{prefix}-{hashlib.sha256(identity.encode()).hexdigest()}.json'


class QuotaSourcesTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.home / quota._ROOT
        (self.root / 'devices').mkdir(parents=True)
        (self.root / 'deletions').mkdir()
        self.enterContext(patch.object(quota.socket, 'gethostname', return_value='my-mac.local'))

    def publish(self, *providers, name='here', host='My-Mac', revision=5):
        doc = {'schemaVersion': 1, 'kind': 'device', 'deviceId': name, 'revision': revision,
               'record': {'deviceId': name, 'hostname': host, 'updatedAt': utc(),
                          'today': {'totalTokens': 9999999},
                          'limits': {'refreshMs': 300000, 'providers': providers}}}
        path = self.root / 'devices' / filename('device', name)
        path.write_text(json.dumps(doc))
        return path

    def rows(self):
        result = quota.collect(self.home, NOW)
        self.assertLessEqual(len(result), 8)
        self.assertEqual({r.provider for r in result}, {'Codex', 'Gemini', 'Grok', 'DeepSeek'})
        self.assertNotIn('private', repr(result))
        return result

    def test_home_snapshot(self):
        source = self.publish(
            provider('codex', window(left=97, productId='codex', limitId='codex')),
            provider('antigravity', window(label='Gemini weekly'),
                     window(300, 0, label='Gemini 5-hour', seconds=4500),
                     window(300, 99, label='Claude/GPT 5-hour'), window(label='Claude/GPT weekly')),
            provider('grok', window(left=42, kind='billing', label='Weekly')),
            provider('deepseek', balance={'currency': 'CNY', 'amount': 12.3, 'todaySpend': 6.2}))
        before = source.read_bytes()
        rows = self.rows()
        self.assertEqual([(r.provider, r.label) for r in rows], [
            ('Codex', '周'), ('Gemini', '5h'), ('Gemini', '周'), ('Grok', '周'), ('DeepSeek', '余额')])
        self.assertEqual(rows[0], quota.Quota('Codex', '周', 97, 50, NOW + 10080 * 30))
        self.assertEqual(rows[1], quota.Quota('Gemini', '5h', 0, 25, NOW + 4500))
        self.assertEqual(rows[3].remaining, 42)
        self.assertEqual(rows[4], quota.Quota('DeepSeek', '余额', None, None, None, '¥12.30'))
        self.assertEqual(before, source.read_bytes())

    def test_real_session_and_weekly_not_additional_model_limit(self):
        self.publish(provider('codex', window(left=80), window(300, None, usedPercent=85.5),
                              window(300, 75, limitId='other'), window(300, 70, additional=True)),
                     provider('claude', window(left=100)))
        self.assertEqual([(row.label, row.remaining) for row in self.rows()[:2]],
                         [('5h', 14.5), ('周', 80)])

    def test_missing_or_failed_never_infers_exhaustion_from_spend(self):
        for path in [None, self.publish(provider('codex', window(left=0), status='failed'),
                                        provider('grok', status='notConfigured'))]:
            if path:
                path.write_text('{')
            self.assertTrue(all(r.remaining is None and not r.amount for r in self.rows()))

    def test_ignore_unlabelled_other_agent_and_hidden_windows(self):
        self.publish(provider('antigravity', window(label='Claude/GPT weekly'), window()),
                     provider('codex', dict(window(), showMeter=False), window(metric='credits')))
        self.assertTrue(all(r.remaining is None for r in self.rows()))

    def test_select_current_account_and_latest_matching_sample(self):
        self.publish(provider('grok', window(left=12), age=100))
        self.publish(provider('grok', window(left=23), age=5, account='other'), name='second', host='remote')
        self.assertEqual(self.rows()[2].remaining, 12)
        self.publish(provider('grok', window(left=34), age=30), name='third', host='mobile')
        self.assertEqual(self.rows()[2].remaining, 34)

    def test_unresolved_account_ambiguity_is_not_a_total(self):
        self.publish(provider('codex', window(left=10)), name='first', host='remote')
        self.publish(provider('codex', window(left=22), account='other'), name='second', host='remote2')
        self.assertIsNone(self.rows()[0].remaining)

    def test_ignore_retired_sources_and_corrupt_tombstones(self):
        self.publish(provider('codex', window()))
        writer = 'writer1'
        marker = self.root / 'deletions' / filename('writer', writer)
        marker.write_text(json.dumps({'schemaVersion': 1, 'kind': 'device-deletions',
                                     'writerId': writer, 'revision': {'counter': 3, 'writerId': writer},
                                     'deletions': [{'targetDeviceId': 'here', 'targetDeviceRevision': 5}]}))
        self.assertIsNone(self.rows()[0].remaining)
        self.publish(provider('codex', window()), revision=6)
        self.assertEqual(self.rows()[0].remaining, 65)
        marker.write_text('{')
        self.assertIsNone(self.rows()[0].remaining)

    def test_invalid_window_isolated_from_other_windows_and_providers(self):
        for value in [-1, True, 101, '50', float('inf'), float('nan'), None]:
            self.publish(provider('grok', window(300, value), window(left=3)),
                         provider('codex', window(left=value)),
                         provider('deepseek', balance={'amount': 1, 'currency': []}))
            self.assertEqual([r.remaining for r in self.rows()], [None, None, 3, None])

    def test_stale_after_two_refreshes_no_false_pace_warning(self):
        self.publish(provider('codex', window(), age=601),
                     provider('grok', window(), age=600),
                     provider('deepseek', age=86400, balance={'amount': 180, 'currency': 'CNY'}))
        rows = self.rows()
        self.assertTrue(rows[0].stale)
        self.assertEqual(rows[0].remaining, 65)
        self.assertIsNone(rows[0].threshold)
        self.assertFalse(rows[2].stale)
        self.assertFalse(rows[-1].amount)

    def test_reject_future_and_already_reset_values(self):
        self.publish(provider('codex', window(seconds=0)),
                     provider('grok', window(seconds=-1)),
                     provider('deepseek', age=-301, balance={'amount': 5, 'currency': 'USD'}))
        self.assertTrue(all(r.remaining is None and not r.amount for r in self.rows()))

    def test_pace_requires_meaningful_time_window(self):
        self.publish(provider('codex', dict(window(), resetsAt=None)),
                     provider('grok', window(seconds=604801)),
                     provider('antigravity', window(label='Gemini weekly', boundaryKind='expiry')))
        rows = self.rows()
        self.assertTrue(all(r.remaining == 65 and r.threshold is None for r in rows[:3]))
        self.assertIsNone(rows[0].reset_at)
        self.assertIsNone(rows[1].reset_at)

    def test_wallet_no_fictitious_percentage_or_reset(self):
        self.publish(provider('deepseek', window(metric='credits', remaining=0, currency='USD')))
        self.assertEqual(self.rows()[-1], quota.Quota('DeepSeek', '余额', None, None, None, '$0.00'))
        self.publish(provider('deepseek', balance={'currency': 'private-unit', 'amount': 12.4}))
        self.assertFalse(self.rows()[-1].amount)

    def test_wrong_schema_and_symlink_are_not_quota_sources(self):
        path = self.publish(provider('grok', window()))
        doc = json.loads(path.read_text())
        path.write_text(json.dumps(dict(doc, schemaVersion=99)))
        self.assertIsNone(self.rows()[2].remaining)
        path.write_text(json.dumps(doc))
        real = self.home / 'other'
        path.rename(real)
        path.symlink_to(real)
        self.assertIsNone(self.rows()[2].remaining)
        self.assertIsNone(quota.collect(self.home / 'missing', NOW)[2].remaining)


if __name__ == '__main__':
    unittest.main()
