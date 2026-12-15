"""Synthetic AIC2 sources and clocks. No installed assistant data is read."""
import asyncio
from datetime import datetime, timedelta
from pathlib import Path
import struct
import sys
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import team_status as team


STAMP = datetime(2026, 12, 14, 13, 7, tzinfo=team.SHANGHAI)
NOW = int(STAMP.timestamp())
HOME = Path('/synthetic-home')


class TeamTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.sources = [Mock(return_value=[]) for _ in range(3)]
        self.sources.append(Mock(return_value=([], 0, 0, 0)))
        self.enterContext(patch.dict(sys.modules, {
            'collab_codex': SimpleNamespace(collect=self.sources[0]),
            'collab_local': SimpleNamespace(collect_claude=self.sources[1],
                                            collect_hermes=self.sources[2]),
            'collab_remote': SimpleNamespace(collect=self.sources[3]),
        }))
        self.clock = self.enterContext(patch.object(team, '_now', return_value=STAMP))
        self.cache = team.TeamCache(HOME)
        self.addAsyncCleanup(self.cache.close)

    async def frame(self):
        status, frame = await self.cache.get()
        self.assertEqual((status, len(frame)), (200, 92))
        magic, h, m, reserved, event = struct.unpack_from('<4sBBHI', frame)
        stamp = self.clock.return_value
        self.assertEqual((magic, h, m, reserved), (b'AIC2', stamp.hour, stamp.minute, 0))
        rows = []
        self.events = []
        for offset in (12, 32, 52, 72):
            rows.append(struct.unpack_from('<BB5H', frame, offset))
            total, online, local, reserved, pending = struct.unpack_from('<4BI', frame, offset+12)
            self.assertEqual(reserved, 0)
            self.assertEqual(bool(rows[-1][3]), bool(pending))
            self.events.append(pending)
            if offset < 72:
                self.assertEqual((total, online, local), (0, 0, 0))
            else:
                self.remote = total, online, local
                self.assertLessEqual(online, total)
                self.assertIn(local, (0, 1))
                self.assertEqual(bool(rows[-1][0]), bool(online or local))
        self.assertEqual(bool(event), any(row[0] > 1 for row in rows))
        return event, rows

    def advance(self, seconds=12):
        self.clock.return_value += timedelta(seconds=seconds)

    async def test_order_dedup_priority_and_shared_briefing(self):
        self.sources[0].return_value = [
            ('private-task', 'failed', NOW-500, 'chat'),
            ('private-task', 'waiting', NOW-130, 'code'),
            ('a', 'running', NOW, 'chat'), ('b', 'failed', NOW, 'automation'),
            ('c', 'done', NOW-1, 'automation'), ('d', 'waiting', NOW-300, 'chat'),
        ]
        self.sources[1].return_value = [
            ('a', 'running', NOW-61, 'chat'), ('b', 'done', NOW, 'code'),
        ]
        self.sources[2].return_value = [
            ('a', 'done', NOW-125, 'job'), ('b', 'failed', NOW-60, 'board'),
        ]
        (event, rows), brief = await asyncio.gather(self.frame(), self.cache.brief())
        self.assertNotEqual(event, 0)
        self.assertEqual(rows, [
            (3, 5, 1, 2, 1, 1, 2), (2, 1, 1, 0, 0, 1, 1), (4, 4, 0, 0, 1, 1, 1),
            (0,)*7,
        ])
        for text in ('先看Codex', '2项待处理', '2项进行中', '完成3项', '失败2项'):
            self.assertIn(text, brief)
        self.assertLessEqual(len(brief), 82)
        self.assertNotIn('private-task', brief)
        self.assertNotIn(b'private-task', (await self.cache.get())[1])
        self.advance(11)
        await self.cache.get()
        for source in self.sources:
            source.assert_called_once_with(HOME, NOW)
        self.advance(1)
        await self.cache.brief()
        for source in self.sources:
            self.assertEqual(source.call_count, 2)

    async def test_missing_idle_invalid_and_private_exception(self):
        self.sources[0].side_effect = PermissionError('private-path')
        self.sources[2].return_value = [('private-key', 'unknown', NOW, 'code')]
        with self.assertNoLogs(level='WARNING'):
            event, rows = await self.frame()
        self.assertEqual(event, 0)
        self.assertEqual(rows, [(0,)*7, (1, 0, 0, 0, 0, 0, 0), (0,)*7, (0,)*7])
        brief = await self.cache.brief()
        self.assertIn('暂不可用', brief)
        self.assertNotIn('private', brief)
        self.sources[1].side_effect = RuntimeError('private-error')
        self.advance()
        self.assertEqual(await self.frame(), (0, [(0,)*7]*4))
        self.assertIn('无法读取', await self.cache.brief())
        self.assertNotIn('0项', await self.cache.brief())

    async def test_invalid_time_or_container_does_not_claim_idle(self):
        self.sources[0].return_value = [('future', 'running', NOW+1, 'code')]
        self.sources[1].return_value = [('invalid', 'running', True, 'chat')]
        self.sources[2].return_value = {}
        self.assertEqual(await self.frame(), (0, [(0,)*7]*4))
        self.advance()
        for source in self.sources[:3]:
            source.return_value = []
        self.sources[3].return_value = ([], 0, 0, 1)
        self.assertEqual(await self.frame(), (0, [(1, 0, 0, 0, 0, 0, 0)]*4))
        self.assertIn('暂无任务记录', await self.cache.brief())
        self.assertIn('仅本机可用', await self.cache.brief())

    async def test_change_token_tracks_tasks_not_age_or_order(self):
        tasks = [('a', 'done', NOW-65, 'job'), ('b', 'done', NOW-1, 'automation')]
        self.sources[0].return_value = tasks
        event, rows = await self.frame()
        self.assertEqual(rows[0], (5, 2, 0, 0, 0, 2, 0))
        self.advance(120)
        self.sources[0].return_value = [('b', 'done', NOW, 'automation'), tasks[0]]
        same, rows = await self.frame()
        self.assertEqual(same, event)
        self.assertEqual(rows[0][-1], 2)
        self.advance()
        self.sources[0].return_value[1] = ('x', 'done', NOW-65, 'job')
        changed, _ = await self.frame()
        self.assertNotEqual(changed, event)
        self.advance()
        self.sources[0].return_value[1] = ('x', 'failed', NOW-65, 'job')
        self.assertNotEqual((await self.frame())[0], changed)

    async def test_t3_local_remote_unavailable_and_partial_coverage(self):
        for availability, state in [((255, 0, 0), 0), ((2, 0, 1), 1),
                                    ((255, 255, 0), 1), ((2, 1, 1), 1)]:
            self.sources[3].return_value = ([], *availability)
            event, rows = await self.frame()
            self.assertEqual((event, rows[3], self.remote), (0, (state, 0, 0, 0, 0, 0, 0), availability))
            voice = await self.cache.brief()
            total, online, local = availability
            self.assertIn(f'远端{total}台，已同步{online}台', voice)
            self.assertEqual('本机未接入' in voice, not local)
            self.advance()
        self.sources[3].side_effect = OSError('private-host')
        _, rows = await self.frame()
        self.assertEqual((rows[3], self.remote), ((0,)*7, (0, 0, 0)))
        self.assertIn('远端状态未知', await self.cache.brief())
        self.assertNotIn('private-host', await self.cache.brief())

    async def test_cold_remote_poll_rechecks_then_returns_to_regular_ttl(self):
        self.sources[3].return_value = ([], 2, 0, 1)
        await self.frame()
        self.sources[3].return_value = ([], 2, 2, 1)
        self.advance(7)
        await self.frame()
        self.assertEqual(self.remote, (2, 2, 1))
        self.advance(7)
        await self.frame()
        self.assertEqual(self.sources[3].call_count, 2)

    async def test_malformed_availability_and_stale_remote_rows_never_claim_idle(self):
        for bad in [(256, 1, 0), (1, 2, 1), (0, -1, 0), (0, 0, 2), (0, 0, True), (1, 1.0, 0)]:
            self.sources[3].return_value = ([], *bad)
            self.assertEqual((await self.frame())[1][3], (0,)*7)
            self.assertEqual(self.remote, (0, 0, 0))
            self.advance()
        self.sources[3].return_value = ([('old', 'waiting', NOW, 'code')], 3, 0, 0)
        self.assertEqual((await self.frame())[1][3], (0,)*7)
        self.assertEqual(self.remote, (3, 0, 0))
        self.assertNotIn('待处理', await self.cache.brief())

    async def test_waiting_token_only_tracks_distinct_pending_ids(self):
        wait = [('a', 'waiting', NOW-60, 'chat'), ('b', 'waiting', NOW-10, 'code')]
        self.sources[0].return_value = [('c', 'waiting', NOW, 'code')]
        self.sources[3].return_value = (wait + [wait[0]], 2, 1, 1)
        event, rows = await self.frame()
        self.assertEqual(rows[3], (3, 5, 0, 2, 0, 0, 0))
        original = self.events
        self.advance(120)
        self.sources[3].return_value = ([('b', 'waiting', NOW, 'code'), wait[0]], 2, 2, 0)
        self.assertEqual((await self.frame())[0], event)
        self.assertEqual(self.events, original)
        self.advance()
        changed = [('a', 'waiting', NOW, 'board'), wait[1], ('job', 'failed', NOW, 'job')]
        self.sources[3].return_value = (changed, 2, 2, 0)
        after, _ = await self.frame()
        self.assertNotEqual(after, event)
        self.assertEqual(self.events, original)
        self.advance()
        changed[1] = ('other', 'waiting', NOW-10, 'code')
        self.assertNotEqual((await self.frame())[0], after)
        self.assertEqual(self.events[:3], original[:3])
        self.assertNotEqual(self.events[3], original[3])
        self.advance()
        self.sources[3].return_value = ([('other', 'done', NOW, 'code')], 2, 1, 1)
        await self.frame()
        self.assertEqual(self.events[3], 0)

    async def test_brief_names_pending_sources_before_progress(self):
        def tasks(**counts):
            return [(f'{status}-{n}', status, NOW, 'code')
                    for status, count in counts.items() for n in range(count)]

        self.sources[0].return_value = tasks(running=2, done=3)
        self.sources[1].return_value = tasks(waiting=1, done=2)
        self.sources[2].return_value = tasks(failed=1, done=4)
        self.sources[3].return_value = (tasks(waiting=2, done=1), 2, 1, 1)
        self.assertEqual(await self.cache.brief(),
                         '先看Claude Code、T3 Code，共3项待处理。T3远端2台，已同步1台。2项进行中。今天失败1项，完成10项。')
        self.advance()
        many = tasks(waiting=1001, running=1002, failed=1003, done=1004)
        for source in self.sources[:3]:
            source.return_value = many
        self.sources[3].return_value = (many, 255, 254, 0)
        _, rows = await self.frame()
        self.assertEqual(rows, [(3, 5, 999, 999, 999, 999, 0)]*4)
        voice = await self.cache.brief()
        self.assertLessEqual(len(voice), 82)
        for word in ('Codex', 'Claude', 'Hermes', 'T3', '4004项待处理', '远端255台，已同步254台'):
            self.assertIn(word, voice)

    async def test_age_and_counts_saturate_only_on_wire(self):
        self.sources[0].return_value = [
            (str(n), 'done', NOW, 'job') for n in range(1001)
        ] + [('long-wait', 'waiting', NOW-70000*60, 'board')]
        self.sources[1].side_effect = self.sources[2].side_effect = OSError()
        _, rows = await self.frame()
        self.assertEqual(rows[0], (3, 4, 0, 1, 0, 999, 65535))
        voice = await self.cache.brief()
        self.assertIn('完成1001项', voice)
        self.assertLessEqual(len(voice), 82)
        huge = team._Row(2, counts=(10**12,)*4)
        self.assertLessEqual(len(team._brief([huge, team._Row(0), team._Row(0), team._Row(0)])), 82)

    async def test_shanghai_midnight_and_clock_rollback_invalidate_cache(self):
        self.clock.return_value = STAMP.replace(hour=23, minute=59, second=59)
        self.sources[0].return_value = [('yesterday', 'done', NOW, 'chat')]
        self.assertNotEqual((await self.frame())[0], 0)
        self.advance(1)
        self.assertEqual((await self.frame())[0], 0)
        self.advance(-1)
        self.assertNotEqual((await self.frame())[0], 0)
        self.assertEqual(self.sources[0].call_count, 3)

    def stall_first(self):
        loop = asyncio.get_running_loop()
        started, release = asyncio.Event(), threading.Event()
        self.addCleanup(release.set)

        def slow(home, now):
            loop.call_soon_threadsafe(started.set)
            release.wait(3)
            return [('late', 'done', now, 'chat')]

        self.sources[0].side_effect = slow
        return started, release

    async def test_midnight_during_collection_never_relabels_a_late_result(self):
        self.clock.return_value = STAMP.replace(hour=23, minute=59, second=59)
        started, release = self.stall_first()
        pending = asyncio.create_task(self.frame())
        await asyncio.wait_for(started.wait(), 1)
        self.advance(2)
        self.sources[0].side_effect = None
        release.set()
        event, rows = await pending
        self.assertEqual((event, rows[0][0]), (0, 1))
        self.assertEqual(self.sources[0].call_count, 2)

    async def test_timeout_preserves_other_sources_and_limits_outstanding_reads(self):
        _, release = self.stall_first()
        self.sources[1].return_value = [('b', 'running', NOW, 'code')]
        with patch.object(team, 'READ_SECONDS', .1):
            event, rows = await self.frame()
            self.assertEqual([r[0] for r in rows], [0, 2, 1, 0])
            self.advance()
            self.assertEqual((await self.frame())[0], event)
        self.assertEqual(self.sources[0].call_count, 1)
        self.sources[0].side_effect = None
        release.set()
        await asyncio.wait_for(self.cache._workers[0], 1)
        self.advance()
        event2, rows = await self.frame()
        self.assertEqual((event2, rows[0][0]), (event, 1))

    async def test_cancelled_request_does_not_interrupt_another_reader(self):
        started, release = self.stall_first()
        abandoned = asyncio.create_task(self.cache.brief())
        await asyncio.wait_for(started.wait(), 1)
        abandoned.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await abandoned
        release.set()
        self.assertNotEqual((await self.frame())[0], 0)
        self.assertEqual(self.sources[0].call_count, 1)

    async def test_close_does_not_wait_for_blocked_reader_or_reopen(self):
        started, release = self.stall_first()
        pending = asyncio.create_task(self.frame())
        await asyncio.wait_for(started.wait(), 1)
        await asyncio.wait_for(self.cache.close(), .5)
        self.assertEqual(await pending, (0, [(0,)*7]*4))
        release.set()
        await self.cache.close()
        self.assertEqual(await self.frame(), (0, [(0,)*7]*4))
        self.assertEqual(self.sources[0].call_count, 1)


if __name__ == '__main__':
    unittest.main()
