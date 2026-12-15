"""Center protocol tests using only generated data and disposable state."""
import asyncio
from datetime import datetime, timedelta
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

import work_center as w
from quota_sources import Quota

STAMP = datetime(2026, 1, 1, 12, 34, tzinfo=w.SHANGHAI)
NOW = int(STAMP.timestamp())


def record(key='task', state='done', flag=None, age=0, title='工作记录'):
    return key, state, NOW-age, 'chat', title, flag


def row(data, i):
    return w.ROW.unpack_from(data, w.HEADER.size + w.ROW.size*i)


def items(data):
    return [w.ITEM.unpack_from(data, w.HEADER.size + 8*w.ROW.size + w.ITEM.size*i)
            for i in range(data[6])]


class CenterTests(unittest.TestCase):
    def test_native_fallback_and_filter(self):
        records = [record('complete', flag=True), record('old', flag=False),
                   record('result'), record('message', 'unread', True),
                   record('cleared', flag=True, age=9), record('cleared', flag=False),
                   record('unsafe', 'approval', title='/tmp/doc.txt')]
        tasks = w._tasks(0, records, NOW)
        self.assertEqual([t.category for t in tasks], [5, 6, 5, 1])
        self.assertEqual(tasks[-1].title, '')
        self.assertEqual(w._tasks(0, [record('result', age=30)], NOW)[0].category, 6)
        self.assertNotEqual(w._tasks(0, [record('result', age=30)], NOW)[0].identity, tasks[1].identity)
        self.assertEqual(w._tasks(0, [record('unsafe', 'approval', age=9)], NOW)[0].identity,
                         tasks[-1].identity)
        with self.assertRaises(ValueError):
            w._tasks(1, [record(age=-1)], NOW)

    def test_wire_presence_priority_and_receipt(self):
        tasks = w._tasks(0, [record(str(i), s, f) for i, (s, f) in enumerate([
            ('running', None), ('approval', None), ('waiting', None), ('interrupted', None),
            ('failed', None), ('done', True), ('done', None)])], NOW)
        sources = [w.Source(True, tasks), w.Source(True), w.Source(), w.Source(True, (), (2,1,1)),
                   w.Source(True), w.Source(True), w.Source(True, ()), w.Source()]
        data, offered = w.encode(sources, {'Gemini'}, [], set(), STAMP)
        self.assertEqual(len(data), 2412)
        self.assertEqual(w.HEADER.unpack_from(data)[:5], (b'AIC3',12,34,7,0))
        self.assertEqual([i[2] for i in items(data)], list(range(1,8)))
        self.assertEqual(row(data, 0)[2:6], (1,2,2,1))
        self.assertEqual(row(data, 0)[12:], (1,1,1,0))
        self.assertEqual(row(data, 3)[7:10], (2,1,1))
        self.assertEqual([row(data, i)[10] for i in range(8)], [1,5,0,1,7,5,5,0])
        self.assertEqual([row(data, i)[0] for i in (4,6)], [0,1])
        self.assertEqual(offered, {tasks[-1].identity})
        data, offered = w.encode(sources, None, [], {t.identity for t in tasks}, STAMP)
        self.assertEqual([i[2] for i in items(data)], [1,2,3,4,5,7])
        self.assertFalse(offered)

    def test_bounded_details_count_all_and_keep_other_sources(self):
        many = w._tasks(0, [record(str(i),'approval',title='报告'*15) for i in range(50)], NOW)
        sources = [w.Source(True, many), w.Source(True,w._tasks(1,[record()],NOW))]+[w.Source()]*6
        data, offered = w.encode(sources, None, [], set(), STAMP)
        self.assertEqual(len(items(data)), 24)
        self.assertEqual(row(data, 0)[3], 50)
        self.assertEqual(len(offered), 1)
        self.assertEqual(len(items(data)[0][-1].rstrip(b'\0').decode()), 21)

    def test_quota_units(self):
        def unpack(*args):
            return w.QUOTA.unpack(w._quota(Quota(*args), NOW))
        self.assertEqual(unpack('Gemini','周',.1,99.98,NOW+61,'',True)[:5], (2,1,99,1,2))
        self.assertEqual(unpack('Codex','5h',0,100,NOW)[:5], (1,0,100,0,0))
        self.assertEqual(unpack('DeepSeek','余额',None,None,None,'¥8.50')[:5],
                         (4,255,255,0,0xffffffff))

    def test_partial_coverage(self):
        self.assertEqual(w._tasks(3,[record(age=90)],NOW)[0].identity,
                         w._tasks(3,[record()],NOW)[0].identity)
        with patch.object(w.collab_remote, 'present', return_value=True), \
             patch.object(w.collab_remote, 'collect_center', return_value=([],2,0,0)) as read:
            self.assertEqual(w._collect(3,None,NOW), w.Source(True,None,(2,0,0)))
            read.return_value = ([],2,1,0)
            self.assertEqual(w._collect(3,None,NOW), w.Source(True,(),(2,1,0)))
            read.side_effect = OSError
            self.assertEqual(w._collect(3,None,NOW), w.Source(True))


class CacheTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.state = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.cache = w.CenterCache(self.state, self.state)
        self.addAsyncCleanup(self.cache.close)
        self.clock = self.enterContext(patch.object(w,'_now',return_value=STAMP))
        self.sources = [w.Source(True,w._tasks(0,[record(),record('native',flag=True)],NOW))]+[w.Source()]*7
        self.reader = self.enterContext(patch.object(w,'_collect',side_effect=lambda i,h,n:self.sources[i]))
        self.enterContext(patch.object(w,'_processes',return_value=set()))
        self.enterContext(patch.object(w.quota_sources,'collect',return_value=[]))

    async def test_receipts_private_durable_and_day_limited(self):
        new, native = [t.identity for t in self.sources[0].tasks]
        for ack in (new, native, new+1):
            status, data = await self.cache.get(ack,lambda:True)
            self.assertEqual((status,len(items(data))), (200,2))
        self.assertFalse(self.cache.file.exists())
        self.assertEqual(await self.cache.get(new,lambda:False), (401,b''))
        self.assertEqual(self.cache.seen, set())
        data = (await self.cache.get(new,lambda:True))[1]
        self.assertEqual([i[0] for i in items(data)], [native])
        self.assertEqual(self.reader.call_count,8)
        self.assertEqual(self.cache.file.stat().st_mode & 0o777,0o600)
        self.assertEqual(len(self.cache.file.read_bytes()),12)
        reboot = w.CenterCache(self.state,self.state)
        self.addAsyncCleanup(reboot.close)
        self.assertEqual((await reboot.get(0,lambda:True))[1], data)
        self.clock.return_value += timedelta(days=1)
        await reboot.get(0,lambda:True)
        self.assertFalse(reboot.seen)

    async def test_expired_session_and_midnight(self):
        self.assertEqual(await self.cache.get(0,iter((True,False)).__next__), (401,b''))
        self.assertFalse(self.cache.offered)
        self.clock.side_effect = [STAMP,STAMP+timedelta(days=1)]
        self.assertEqual(await self.cache.get(0,lambda:True), (202,b''))
        self.assertFalse(self.cache.offered)

    async def test_cold_t3_retry_accepts_filled_cache(self):
        self.sources[3] = w.Source(True,(),(2,0,1))
        self.assertEqual(row((await self.cache.get(0,lambda:True))[1],3)[8],0)
        self.sources[3] = w.Source(True,(),(2,2,1))
        self.clock.return_value += timedelta(seconds=7.5)
        self.assertEqual(row((await self.cache.get(0,lambda:True))[1],3)[8],2)

    async def test_worker_timeout_and_recovery(self):
        await asyncio.gather(*(self.cache.get(0,lambda:True) for _ in range(3)))
        self.assertEqual(self.reader.call_count,8)
        gate = threading.Event()
        def collect(i,h,n):
            if not i:
                gate.wait(2)
            return self.sources[i]
        self.reader.side_effect = collect
        try:
            with patch.object(w,'TIMEOUT',.05):
                for _ in range(2):
                    self.clock.return_value += timedelta(seconds=11)
                    data = (await self.cache.get(0,lambda:True))[1]
                    self.assertEqual((row(data,0)[0],row(data,0)[10],len(items(data))), (0,1,0))
                self.assertEqual(self.reader.call_count,23)
        finally:
            gate.set()
        await asyncio.wait_for(self.cache.workers[0], 2)
        self.assertIsNone(self.cache.sample[0][0].tasks)
        self.clock.return_value += timedelta(seconds=11)
        self.assertEqual(len(items((await self.cache.get(0,lambda:True))[1])),2)
