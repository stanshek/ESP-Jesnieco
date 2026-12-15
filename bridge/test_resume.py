"""Loopback-only continuity tests with disposable credentials and a fake native pipe."""
import asyncio
import threading
import unittest
from unittest.mock import patch

import pin_server as server
import test_pin_server as fixtures

TURN = '4ab9' * 8
OTHER = 'ed01' * 8


class ResumeTests(unittest.IsolatedAsyncioTestCase):
    # Reuse the isolated PIN/ASR/TTS harness without rediscovering its tests.
    asyncSetUp = fixtures.PinServerTests.asyncSetUp
    enroll = fixtures.PinServerTests.enroll
    post = fixtures.PinServerTests.post
    unpack = fixtures.PinServerTests.unpack
    frame = fixtures.PinServerTests.frame
    calls = fixtures.PinServerTests.calls

    async def request(self, token, op='resume', ticket=TURN, status=200):
        path = {'ask': '/voice', 'pause': '/pause'}.get(op, '/action')
        body = {'ask': fixtures.PCM, 'pause': b''}.get(op, op.encode())
        headers = [('Authorization', 'Bearer ' + token), ('Content-Type', fixtures.BINARY)]
        if ticket is not None:
            for value in ticket if isinstance(ticket, tuple) else (ticket,):
                headers.append(('X-Jesnieco-Turn', value))
        async with self.client.post(path, data=body, headers=headers) as response:
            self.assertEqual(response.status, status, op)
            self.assertEqual(response.content_type, fixtures.BINARY)
            payload = await response.read()
        if status != 200:
            self.assertEqual(payload, b'')
        elif op == 'pause':
            self.assertEqual(payload, b'ok')
            self.assertFalse(self.access.valid(token))
        else:
            return self.unpack(payload)[:2]

    async def unlock(self):
        return (await self.post('/unlock', self.pin)).decode()

    def slow_turn(self):
        entered, finish = asyncio.Event(), asyncio.Event()

        async def native(pipe, op, text):
            pipe.calls.append((op, text))
            entered.set()
            await asyncio.wait_for(finish.wait(), 5)
            return {'kind': 'answer', 'text': '原任务的结果'}

        self.enterContext(patch.object(fixtures.FakeGateway, 'call', native))
        return entered, finish

    async def test_in_flight_resume_pin_required_then_poll(self):
        old = await self.enroll()
        _, finish = self.slow_turn()
        with patch.object(server, 'POLL_SECONDS', .02):
            self.assertEqual((await self.request(old, 'ask'))[0], 'W')
            await self.request(old, 'pause')
            await self.request(old, status=401)
            await self.request(fixtures.DEVICE, status=401)
            await self.post('/unlock', self.wrong, status=401)
            fresh = await self.unlock()
            await self.request(fresh, 'poll', None, status=409)
            await self.request(fresh, ticket=OTHER, status=409)
            await self.request(fresh, 'ask', status=409)
            expiry = self.access._deadline, self.access._wall_deadline
            self.assertEqual((await self.request(fresh))[0], 'W')
            finish.set()
            self.assertEqual((await self.frame(fresh, 'poll'))[:2], ('R', '原任务的结果'))
            self.assertEqual(expiry, (self.access._deadline, self.access._wall_deadline))
            self.assertEqual(len(self.calls), 1)
            self.asr.assert_awaited_once()

    async def test_old_handler_cannot_consume_reclaimed_result(self):
        old = await self.enroll()
        entered, finish = self.slow_turn()
        original = asyncio.create_task(self.request(old, 'ask', status=401))
        await asyncio.wait_for(entered.wait(), 2)
        await self.request(old, 'pause')
        fresh = await self.unlock()
        with patch.object(server, 'POLL_SECONDS', .02):
            self.assertEqual((await self.request(fresh))[0], 'W')
        finish.set()
        await asyncio.wait_for(original, 2)
        self.assertEqual((await self.frame(fresh, 'poll'))[:2], ('R', '原任务的结果'))
        self.assertEqual(len(self.calls), 1)
        self.tts.assert_called_once()

    async def test_repin_after_lost_pause_or_lost_resume_keeps_first_page(self):
        old = await self.enroll()
        text = '甲' * server.MAX_SPOKEN + '第二段'
        self.replies.append(('answer', text))
        first = await self.request(old, 'ask')
        self.assertEqual(first, ('M', text[:-3]))
        await self.request(old, status=409)
        await self.request(old, 'ask', status=409)
        fresh = await self.unlock()  # The pause frame was lost on the network.
        await self.request(old, 'pause', status=401)
        self.assertEqual(await self.request(fresh), first)
        self.assertEqual(await self.request(fresh), first)  # Lost resume frame.
        self.assertEqual((await self.frame(fresh, 'next'))[:2], ('R', '第二段'))
        await self.request(fresh, status=409)
        self.assertEqual(len(self.calls), 1)
        self.asr.assert_awaited_once()

    async def test_expiry_during_speech_caches_reply_keeps_followup_context(self):
        old = await self.enroll()
        self.replies.extend([('clarify', '哪一份？'), ('answer', '看到了。')])
        self.tts.side_effect = lambda text: self.access.close() or fixtures.PCM
        await self.request(old, 'ask', status=401)
        self.tts.side_effect = None
        await self.request(old, 'pause', status=401)
        fresh = await self.unlock()
        self.assertEqual(await self.request(fresh), ('Q', '哪一份？'))
        self.asr.return_value = '昨天那份'
        self.assertEqual(await self.request(fresh, 'ask', OTHER), ('R', '看到了。'))
        self.assertEqual(len(self.sessions), 1)
        self.assertEqual(self.calls, [('ask', '测试问题'), ('ask', '昨天那份')])
        await self.request(fresh, 'pause', OTHER)
        newer = await self.unlock()
        await self.request(newer, status=409)
        self.assertEqual(await self.request(newer, ticket=OTHER), ('R', '看到了。'))

    async def test_manual_lock_during_speech_drops_all_content(self):
        old = await self.enroll()
        entered, finish = threading.Event(), threading.Event()

        def delayed(text):
            entered.set()
            finish.wait(3)
            return fixtures.PCM

        self.tts.side_effect = delayed
        task = asyncio.create_task(self.request(old, 'ask', status=401))
        try:
            self.assertTrue(await asyncio.to_thread(entered.wait, 2))
            await self.post('/lock', key=old)
            self.assertTrue(self.sessions[0].closed)
            await self.request(await self.unlock(), status=409)
        finally:
            finish.set()
            await asyncio.wait_for(task, 2)

    async def test_server_idle_precedes_pause_and_requires_explicit_approval(self):
        old = await self.enroll()
        self.replies.extend([('approval', '核对原生操作'), ('answer', '已处理')])
        approval = await self.request(old, 'ask')
        self.assertEqual(approval, ('A', '核对原生操作'))
        self.access._deadline = 0
        await self.request(old, 'pause', status=401)
        await self.request(old, 'allow', None, status=401)
        fresh = await self.unlock()
        await self.request(fresh, 'allow', None, status=409)
        self.assertEqual(await self.request(fresh), approval)
        self.tts.assert_not_called()
        self.assertEqual(len(self.calls), 1)
        self.assertEqual((await self.frame(fresh, 'allow'))[:2], ('R', '已处理'))
        await self.request(fresh, 'allow', None, status=409)
        await self.request(fresh, 'pause')
        fresh = await self.unlock()
        self.assertEqual(await self.request(fresh), ('R', '已处理'))
        self.assertEqual([op for op, _ in self.calls], ['ask', 'allow'])

    async def test_pause_before_transcription_is_not_a_turn(self):
        old = await self.enroll()
        entered, finish = asyncio.Event(), asyncio.Event()

        async def asr(pcm):
            entered.set()
            await finish.wait()
            return '不应提交'

        self.asr.side_effect = asr
        task = asyncio.create_task(self.request(old, 'ask', status=401))
        await asyncio.wait_for(entered.wait(), 2)
        await self.request(old, 'pause')
        finish.set()
        await asyncio.wait_for(task, 2)
        await self.request(await self.unlock(), status=409)
        self.assertFalse(self.sessions)

    async def test_native_child_still_starting_is_not_a_submitted_turn(self):
        old = await self.enroll()
        entered, _ = self.slow_turn()
        with patch.object(fixtures.FakeGateway, 'submitted', None, create=True):
            original = asyncio.create_task(self.request(old, 'ask', status=401))
            await asyncio.wait_for(entered.wait(), 2)
            await self.request(old, 'pause')
            await asyncio.wait_for(original, 2)
            self.assertTrue(self.sessions[0].closed)
            await self.request(await self.unlock(), status=409)

    async def test_rotation_between_repin_and_resume_fails_closed(self):
        old = await self.enroll()
        await self.request(old, 'ask')
        await self.request(old, 'pause')
        fresh = await self.unlock()
        with patch.object(server, 'device_key', return_value=fixtures.INVALID):
            await self.request(fresh, status=401)
        self.assertFalse(self.access.valid(fresh))
        self.assertTrue(self.sessions[0].closed)
        await self.request(await self.unlock(), status=409)

    async def test_brief_and_camera_cannot_become_resumable_answers(self):
        old = await self.enroll()
        self.asr.return_value = '工作简报'
        self.assertEqual((await self.request(old, 'ask'))[0], 'R')
        await self.request(old, 'pause')
        fresh = await self.unlock()
        await self.request(fresh, status=409)
        self.asr.return_value = '问题'
        await self.request(fresh, 'ask')
        with patch.object(server, 'recognize', return_value='图片文字'):
            await self.frame(fresh, jpeg=fixtures.FAKE_JPEG)
        await self.request(fresh, 'pause')
        await self.request(await self.unlock(), status=409)
        self.assertEqual(len(self.calls), 1)

    async def test_expired_or_hard_locked_while_parked_closes_native_prompt(self):
        token = await self.enroll()
        for mode in ('expired', 'lock', 'wrong-ticket'):
            self.replies.append(('approval', '仍待确认'))
            await self.request(token, 'ask')
            pipe = self.sessions[-1]
            if mode == 'expired':
                with patch.object(server, 'RESUME_SECONDS', 0):
                    await self.request(token, 'pause')
            elif mode == 'lock':
                await self.request(token, 'pause')
                await self.post('/lock', key=await self.unlock())
            else:
                await self.request(token, 'pause', OTHER)
            self.assertTrue(pipe.closed)
            token = await self.unlock()
            await self.request(token, status=409)
            await self.request(token, 'allow', None, status=409)
        self.assertEqual([op for op, _ in self.calls], ['ask'] * 3)

    async def test_verifier_replacement_or_new_device_cannot_claim(self):
        old = await self.enroll()
        await self.request(old, 'ask')
        await self.request(old, 'pause')
        with patch.object(server, 'device_key', return_value=fixtures.INVALID):
            fresh = (await self.post('/unlock', self.pin, fixtures.INVALID)).decode()
            await self.request(fresh, status=409)
        self.assertTrue(self.sessions[0].closed)
        token = await self.unlock()
        await self.request(token, 'ask')
        await self.request(token, 'pause')
        # A new verifier for the same six digits is a different enrollment.
        (self.state / 'pin-access.json').unlink()
        self.assertTrue(self.access.arm())
        self.assertEqual(self.access.unlock(self.pin, enroll=True)[0], 200)
        await self.request(await self.unlock(), status=409)
        self.assertTrue(self.sessions[-1].closed)

    async def test_strict_ticket_and_pause_body_legacy_never_resumes(self):
        old = await self.enroll()
        for bad in ('', TURN.upper(), TURN[:-1], TURN + '0', 'z' * 32, (TURN, TURN)):
            await self.request(old, 'ask', bad, status=400)
            await self.request(old, 'pause', bad, status=400)
            await self.request(old, ticket=bad, status=400)
        await self.request(old, 'pause', None, status=400)
        await self.request(old, ticket=None, status=400)
        await self.post('/pause', b'bad', old, status=400)
        self.asr.assert_not_awaited()
        await self.frame(old)
        await self.request(old, 'pause')
        await self.request(await self.unlock(), status=409)
        self.assertTrue(self.sessions[0].closed)


if __name__ == '__main__':
    unittest.main()
