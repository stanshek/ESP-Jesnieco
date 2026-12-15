"""Exercise the PIN voice protocol on loopback. No real secrets, device or Hermes calls."""
import asyncio
import audioop
from collections import deque
import hashlib
import json
from pathlib import Path
import secrets
import struct
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from aiohttp.test_utils import TestClient, TestServer

from pin_access import PinAccess
import pin_server as server

DEVICE = 'b' * 64
INVALID = 'f' * 64
BINARY = 'application/octet-stream'
ADPCM = 'audio/x-ima-adpcm'
JPEG = 'image/jpeg'
FAKE_JPEG = b'\xff\xd8\xffmock\xff\xd9'  # Stub only. test_camera_text feeds the native reader.
PCM = struct.pack('<hh', 4500, -4500) * 4000
TEAM = b'AIC2' + bytes(88)
BRIEF = '有1项等待处理，2项进行中。今天已完成3项，失败0项。T3 远端已接入2台。'


class FakeGateway:
    def __init__(self, replies):
        self.replies = replies
        self.calls = []
        self.closed = False

    async def call(self, op, text=''):
        if self.closed:
            raise AssertionError('previous session reused')
        self.calls.append((op, text))
        kind, body = self.replies.popleft() if self.replies else ('answer', '已收到。')
        return {'kind': kind, 'text': body}

    async def close(self):
        self.closed = True


class PinServerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.state = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.access = PinAccess(self.state)
        self.addCleanup(self.access.close)
        self.pin = f"0{secrets.randbelow(100000):05d}".encode('ascii')
        self.wrong = b'1' + self.pin[1:]
        # The companion verifier tests exercise real scrypt. Use a cheap test-only
        # digest here so protocol and concurrency tests don't depend on CPU speed.
        self.enterContext(patch('pin_access._derive', lambda pin, salt: hashlib.sha256(salt + pin).hexdigest()))
        self.enterContext(patch.object(server, 'device_key', return_value=DEVICE))
        self.asr = self.enterContext(patch.object(server, 'transcribe', AsyncMock(return_value='测试问题')))
        self.tts = self.enterContext(patch.object(server, 'speak', return_value=PCM))
        self.center = AsyncMock(spec=server.CenterCache)
        self.center.get.return_value = 200, b'AIC3'
        self.enterContext(patch.object(server, 'CenterCache', return_value=self.center))
        self.team = AsyncMock(spec=server.TeamCache)
        self.team.get.return_value = 200, TEAM
        self.team.brief.return_value = BRIEF
        self.enterContext(patch.object(server, 'TeamCache', return_value=self.team))
        self.sessions = []
        self.replies = deque()

        def factory():
            instance = FakeGateway(self.replies)
            self.sessions.append(instance)
            return instance

        self.client = TestClient(TestServer(server.make_app(self.access, factory)))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def post(self, path, data=b'', key=DEVICE, mime=BINARY, status=200):
        headers = {'Content-Type': mime}
        if key is not None:
            headers['Authorization'] = 'Bearer ' + key
        async with self.client.post(path, data=data, headers=headers) as response:
            self.assertIn(response.status, (status,) if isinstance(status, int) else status, path)
            return await response.read()

    async def enroll(self):
        self.assertTrue(self.access.arm())
        token = await self.post('/enroll', self.pin)
        self.assertRegex(token, rb'^[a-f0-9]{64}$')
        self.assertNotEqual(token.decode(), DEVICE)
        return token.decode()

    async def frame(self, token, action=None, compressed=False, jpeg=None):
        if jpeg is not None:
            body = await self.post('/vision', jpeg, token, JPEG)
        elif action is None:
            payload = audioop.lin2adpcm(PCM, 2, None)[0] if compressed else PCM
            body = await self.post('/voice', payload, token, ADPCM if compressed else BINARY)
        else:
            body = await self.post('/action', action.encode('ascii'), token)
        return self.unpack(body)

    def unpack(self, body):
        self.assertGreaterEqual(len(body), 5)
        size, = struct.unpack_from('<I', body)
        self.assertTrue(1 <= size <= 1024)
        self.assertGreaterEqual(len(body), size + 4)
        text = body[4:4 + size].decode('utf-8', errors='strict')
        self.assertIn(text[0], 'RMAWQ')
        return text[0], text[1:], body[4 + size:]

    @property
    def calls(self):
        return [item for session in self.sessions for item in session.calls]

    async def test_one_time_enrollment_and_credential_separation(self):
        await self.post('/check', status=403)
        await self.post('/enroll', self.pin, status=403)
        self.assertTrue(self.access.arm())
        self.assertEqual(await self.post('/check'), b'new')
        await self.post('/enroll', self.pin, INVALID, status=401)
        token = (await self.post('/enroll', self.pin)).decode()
        self.assertTrue(self.access.valid(token))
        self.assertEqual(await self.post('/check'), b'ok')
        await self.post('/enroll', self.wrong, status=409)
        await self.post('/unlock', self.wrong, status=401)
        await self.post('/unlock', self.pin, token, status=401)
        await self.post('/check', key=token, status=401)
        await self.post('/lock', key=DEVICE, status=401)
        self.assertTrue(self.access.valid(token))
        replacement = (await self.post('/unlock', self.pin)).decode()
        self.assertNotEqual(replacement, token)
        await self.post('/voice', PCM, token, status=401)
        self.assertTrue(self.access.valid(replacement))
        self.asr.assert_not_awaited()
        self.assertFalse(self.calls)

    async def test_no_phone_routes_no_anonymous_audio(self):
        for path in ('/owner', '/admin', '/v1/chat/completions', '/v1/models', '/unknown'):
            await self.post(path, status=404)
        async with self.client.get('/owner') as response:
            self.assertEqual(response.status, 404)
        for key in (None, INVALID, DEVICE):
            await self.post('/voice', PCM, key, status=401)
            await self.post('/action', b'allow', key, status=401)
        self.asr.assert_not_awaited()
        self.tts.assert_not_called()
        self.assertFalse(self.calls)

    async def test_session_can_only_be_created_with_six_digit_pin(self):
        self.assertTrue(self.access.arm())
        for invalid in (b'', b'12345', b'1234567', b'12 456', b'12345\n'):
            await self.post('/enroll', invalid, status=(400, 401, 413, 422))
            self.assertFalse(self.access.active())
        self.assertEqual(await self.post('/check'), b'new')
        await self.post('/enroll', self.pin)
        for _ in range(4):
            await self.post('/unlock', self.wrong, status=401)
        await self.post('/unlock', self.wrong, status=429)
        await self.post('/unlock', self.pin, status=429)
        self.asr.assert_not_awaited()

    async def test_two_turns_same_gateway_pcm_and_adpcm(self):
        token = await self.enroll()
        utterances = ['记一下编号', '刚刚的编号是什么']
        self.asr.side_effect = utterances
        self.replies.extend([('answer', '记住了。'), ('answer', '编号是十二。')])
        kind, text, pcm = await self.frame(token)
        self.assertEqual((kind, text), ('R', '记住了。'))
        self.assertTrue(pcm)
        kind, text, packed = await self.frame(token, compressed=True)
        self.assertEqual((kind, text), ('R', '编号是十二。'))
        self.assertTrue(packed)
        self.assertEqual(len(self.sessions), 1)
        self.assertEqual([t for _, t in self.calls], utterances)
        self.assertEqual(self.asr.await_count, 2)
        self.assertEqual(len(self.asr.await_args_list[-1].args[0]), len(PCM))

    async def test_lock_invalidates_voice_actions_and_context(self):
        token = await self.enroll()
        await self.frame(token)
        first = self.sessions[-1]
        self.assertEqual(await self.post('/lock', key=token), b'ok')
        self.assertFalse(self.access.active())
        for action in ('allow', 'deny', 'poll', 'next'):
            await self.post('/action', action.encode(), token, status=401)
        await self.post('/voice', PCM, token, status=401)
        self.assertEqual(self.asr.await_count, 1)
        self.assertEqual(len(self.calls), 1)
        fresh = (await self.post('/unlock', self.pin)).decode()
        await self.frame(fresh)
        self.assertIsNot(first, self.sessions[-1])
        self.assertTrue(first.closed)

    async def test_idle_expiry_no_replay(self):
        token = await self.enroll()
        self.access._deadline = 0
        await self.post('/voice', PCM, token, status=401)
        await self.post('/action', b'next', token, status=401)
        self.asr.assert_not_awaited()
        self.assertFalse(self.calls)

    async def test_usage_requires_a_live_session_and_never_touches_it(self):
        with patch.object(server.UsageCache, 'read') as read:
            for key in (None, INVALID, DEVICE):
                await self.post('/usage', key=key, status=401)
            token = await self.enroll()
            expiry = self.access._deadline, self.access._wall_deadline
            await self.post('/usage', key=DEVICE, status=401)
            await self.post('/usage', b'allow', token, status=400)
            await self.post('/usage?detail=1', key=token, status=404)
            read.assert_not_called()
            for status, payload in [(202, b''), (200, b'TOK2' + bytes(122)), (503, b'')]:
                read.return_value = status, payload
                result = await self.post('/usage', key=token, status=status)
                self.assertEqual(result, payload)
            self.assertEqual(expiry, (self.access._deadline, self.access._wall_deadline))
            await self.post('/lock', key=token)
            await self.post('/usage', key=token, status=401)
            fresh = (await self.post('/unlock', self.pin)).decode()
            self.access._deadline = 0
            await self.post('/usage', key=fresh, status=401)
            self.assertEqual(read.call_count, 3)
        self.assertFalse(self.sessions)
        self.asr.assert_not_awaited()
        self.tts.assert_not_called()

    async def test_usage_rechecks_after_request_read(self):
        token = await self.enroll()
        with patch.object(self.access, 'valid', side_effect=[True, False]), \
             patch.object(server.UsageCache, 'read') as read:
            await self.post('/usage', key=token, status=401)
            read.assert_not_called()

    async def test_center_accepts_only_session_and_optional_nonzero_local_receipt(self):
        for key in (None, DEVICE, INVALID):
            await self.post('/center', key=key, status=401)
        token = await self.enroll()
        deadline = self.access._deadline, self.access._wall_deadline
        for body in (b'allow', bytes(8), b'x'*7, b'x'*9):
            await self.post('/center', body, token, status=400)
        self.center.get.assert_not_awaited()
        for ack in (0, 0xfedcba9876543210):
            body = struct.pack('<Q',ack) if ack else b''
            self.assertEqual(await self.post('/center', body, token), b'AIC3')
            self.assertEqual(self.center.get.await_args.args[0], ack)
        self.assertEqual((self.access._deadline,self.access._wall_deadline), deadline)
        self.assertFalse(self.sessions)
        self.tts.assert_not_called()
        self.asr.assert_not_awaited()
        await self.post('/lock', key=token)
        await self.post('/center', key=token, status=401)

    async def test_center_discards_results_after_lock_or_read_failure(self):
        token = await self.enroll()
        self.center.get.side_effect = RuntimeError('private details')
        self.assertEqual(await self.post('/center', key=token, status=503), b'')
        async def late(ack, valid):
            self.assertTrue(valid())
            self.access.lock(token)
            return 200, b'private'
        self.center.get.side_effect = late
        self.assertEqual(await self.post('/center', key=token, status=401), b'')
        self.assertFalse(self.sessions)

    async def test_team_and_brief_require_empty_post_and_live_pin(self):
        token = await self.enroll()
        for route in ('/team', '/brief'):
            for key in (None, INVALID, DEVICE):
                await self.post(route, key=key, status=401)
            await self.post(route, b'allow', token, status=400)
            await self.post(route, PCM, token, status=400)
            await self.post(route + '?prompt=x', key=token, status=404)
            async with self.client.get(route, headers={'Authorization': 'Bearer ' + token}) as response:
                self.assertEqual(response.status, 404)
            with patch.object(self.access, 'valid', side_effect=[True, False]):
                await self.post(route, key=token, status=401)
        await self.post('/lock', key=token)
        for route in ('/team', '/brief'):
            await self.post(route, key=token, status=401)
        fresh = (await self.post('/unlock', self.pin)).decode()
        self.access._deadline = 0
        for route in ('/team', '/brief'):
            await self.post(route, key=fresh, status=401)
        self.team.get.assert_not_awaited()
        self.team.brief.assert_not_awaited()
        self.tts.assert_not_called()
        self.assertFalse(self.sessions)

    async def test_team_and_brief_are_isolated_and_never_renew(self):
        token = await self.enroll()
        expiry = self.access._deadline, self.access._wall_deadline
        with patch.object(server, 'Dialogue') as dialogue:
            self.assertEqual(await self.post('/team', key=token), TEAM)
            body = await self.post('/brief', key=token)
            self.assertEqual(self.unpack(body), ('R', BRIEF, server.compress(PCM)))
            self.tts.side_effect = RuntimeError()
            self.team.brief.return_value = 'A' + '字' * (server.MAX_SPOKEN - 1)
            self.assertEqual(self.unpack(await self.post('/brief', key=token)),
                             ('R', self.team.brief.return_value, b''))
            dialogue.assert_not_called()
        self.assertEqual(expiry, (self.access._deadline, self.access._wall_deadline))
        self.asr.assert_not_awaited()
        await self.post('/action', b'allow', token, status=409)
        await self.post('/action', b'next', token, status=409)
        self.assertFalse(self.sessions)
        await self.client.close()
        self.team.close.assert_awaited_once()

    async def test_report_failure_is_empty_without_native_fallback(self):
        token = await self.enroll()
        expiry = self.access._deadline
        for bad in ('', ' ', '字' * (server.MAX_SPOKEN + 1), '禁止\x00控制', '两\n行', None, b'not text'):
            self.team.brief.return_value = bad
            self.assertEqual(await self.post('/brief', key=token, status=503), b'')
        self.team.brief.side_effect = RuntimeError('private details')
        self.team.get.side_effect = RuntimeError('private details')
        for route in ('/team', '/brief'):
            self.assertEqual(await self.post(route, key=token, status=503), b'')
        self.assertEqual(expiry, self.access._deadline)
        self.asr.return_value = '工作简报'
        self.assertEqual(await self.post('/voice', PCM, token, status=503), b'')
        self.tts.assert_not_called()
        self.assertFalse(self.sessions)

    async def test_lock_during_collection_rejects_late_team_and_brief(self):
        token = await self.enroll()
        for route, fn, value in (('/team', self.team.get, (200, TEAM)), ('/brief', self.team.brief, BRIEF)):
            entered, resume = asyncio.Event(), asyncio.Event()

            async def delayed():
                entered.set()
                await resume.wait()
                return value

            fn.side_effect = delayed
            request = asyncio.create_task(self.post(route, key=token, status=401))
            await asyncio.wait_for(entered.wait(), 2)
            await self.post('/lock', key=token)
            token = (await self.post('/unlock', self.pin)).decode()
            # A previous generation cannot block the new session's voice channel.
            if route == '/brief':
                fn.side_effect = None
                self.assertEqual(self.unpack(await self.post('/brief', key=token))[:2], ('R', BRIEF))
            resume.set()
            self.assertEqual(await asyncio.wait_for(request, 2), b'')
        self.tts.assert_called_once_with(BRIEF)
        self.assertFalse(self.sessions)

    async def test_brief_rechecks_session_after_synthesis(self):
        token = await self.enroll()
        self.tts.side_effect = lambda _: self.access.close() or PCM
        self.assertEqual(await self.post('/brief', key=token, status=401), b'')
        self.assertFalse(self.sessions)

    async def test_expiry_during_asr_blocks_brief_and_delegation(self):
        token = await self.enroll()
        for text in ('工作简报', '让 Codex 帮我查看测试结果'):
            async def expire(pcm):
                self.access._wall_deadline = 0
                return text

            self.asr.side_effect = expire
            self.assertEqual(await self.post('/voice', PCM, token, status=401), b'')
            token = (await self.post('/unlock', self.pin)).decode()
        self.team.brief.assert_not_awaited()
        self.tts.assert_not_called()
        self.assertFalse(self.sessions)

    async def test_spoken_queries_are_local_only_for_exact_utterances_and_renew_normally(self):
        token = await self.enroll()
        self.access._deadline -= 60
        expiry = self.access._deadline
        with patch.object(server, 'Dialogue') as dialogue:
            for query in ('工作简报。', '汇报任务进度', 'AI 工作简报！'):
                self.asr.return_value = query
                self.assertEqual(await self.frame(token, compressed=True), ('R', BRIEF, server.compress(PCM)))
            self.assertEqual(await self.frame(token), ('R', BRIEF, PCM))
            dialogue.assert_not_called()
        self.assertGreater(self.access._deadline, expiry)
        self.assertEqual(self.team.brief.await_count, 4)
        for text in ('帮我写工作简报', '汇报任务进度并发邮件', 'AI 工作简报的格式是什么？'):
            self.asr.return_value = text
            await self.frame(token)
            self.assertEqual(self.calls[-1], ('ask', text))
        self.assertEqual(self.team.brief.await_count, 4)

    async def test_brief_never_answers_native_prompts_or_replaces_pages(self):
        token = await self.enroll()
        self.replies.extend([('approval', '确认测试操作'), ('clarify', '需要哪份？'),
                             ('clarify', '任务名称？'), ('answer', '甲' * server.MAX_SPOKEN + '尾页')])
        self.assertEqual((await self.frame(token))[0], 'A')
        self.asr.return_value = '工作简报'
        await self.post('/brief', key=token, status=429)
        self.assertEqual(await self.post('/team', key=token), TEAM)
        await self.post('/voice', PCM, token, status=409)
        self.assertEqual((await self.frame(token, 'deny'))[0], 'Q')
        await self.post('/brief', key=token, status=429)
        self.assertEqual((await self.frame(token))[0], 'Q')
        self.assertEqual(self.calls[-1], ('ask', '工作简报'))
        self.asr.return_value = '让 Codex 帮我检查文件'
        self.assertEqual((await self.frame(token))[0], 'M')
        self.assertEqual(self.calls[-1], ('ask', self.asr.return_value))
        await self.post('/brief', key=token, status=429)
        self.asr.return_value = '工作简报'
        await self.post('/voice', PCM, token, status=429)
        self.assertEqual((await self.frame(token, 'next'))[:2], ('R', '尾页'))
        self.team.brief.assert_not_awaited()
        self.assertEqual(self.unpack(await self.post('/brief', key=token))[:2], ('R', BRIEF))
        self.assertEqual([op for op, _ in self.calls], ['ask', 'deny', 'ask', 'ask'])
        self.assertEqual(len(self.sessions), 1)

    async def test_brief_rejected_during_voice_and_pending_poll(self):
        token = await self.enroll()
        entered, resume = asyncio.Event(), asyncio.Event()

        async def delayed(instance, op, text):
            instance.calls.append((op, text))
            entered.set()
            await resume.wait()
            return {'kind': 'answer', 'text': '完成'}

        with patch.object(server, 'POLL_SECONDS', .1), patch.object(FakeGateway, 'call', delayed):
            request = asyncio.create_task(self.frame(token))
            await asyncio.wait_for(entered.wait(), 2)
            await self.post('/brief', key=token, status=429)
            self.assertEqual((await request)[0], 'W')
            await self.post('/brief', key=token, status=429)
            self.asr.return_value = '工作简报'
            await self.post('/voice', PCM, token, status=409)
            resume.set()
            self.assertEqual((await self.frame(token, 'poll'))[:2], ('R', '完成'))
        self.team.brief.assert_not_awaited()
        self.assertEqual(self.calls, [('ask', '测试问题')])

    async def test_brief_does_not_override_camera_continuation(self):
        token = await self.enroll()
        with patch.object(server, 'recognize', AsyncMock(return_value='字' * server.MAX_SPOKEN + '最后一页')):
            self.assertEqual((await self.frame(token, jpeg=FAKE_JPEG))[0], 'M')
        expiry = self.access._deadline
        await self.post('/brief', key=token, status=429)
        self.assertEqual(await self.post('/team', key=token), TEAM)
        self.assertEqual(self.access._deadline, expiry)
        self.assertEqual((await self.frame(token, 'next'))[:2], ('R', '最后一页'))
        self.team.brief.assert_not_awaited()
        self.assertFalse(self.sessions)

    async def test_delegation_is_native_text_only_with_one_shot_approval(self):
        token = await self.enroll()
        for target, text, decision in [('Codex', '让 Codex 帮我审查“测试”项目', 'deny'),
                                       ('Claude Code', '请让 Claude Code 整理一份测试方案', 'allow')]:
            self.asr.return_value = text
            self.replies.extend([('approval', '显示完整参数'), ('answer', '已处理')])
            self.assertEqual(await self.frame(token), ('A', '显示完整参数', b''))
            op, prompt = self.calls[-1]
            self.assertEqual(op, 'ask')
            for phrase in (target, '核实本机', '原生权限', '不得绕过审批', '代替用户批准',
                           '禁止自动转发', '实际回执', '禁止把语音识别文本直接当作命令运行'):
                self.assertIn(phrase, prompt)
            self.assertEqual(json.loads(prompt.splitlines()[-1]), text)
            self.assertEqual((await self.frame(token, decision))[:2], ('R', '已处理'))
            await self.post('/action', decision.encode(), token, status=409)
        self.assertEqual([op for op, _ in self.calls], ['ask', 'deny', 'ask', 'allow'])
        self.team.brief.assert_not_awaited()

    async def test_mentions_and_questions_do_not_add_delegation_instructions(self):
        token = await self.enroll()
        for text in ('Codex 是什么', '不要让 Claude Code 处理', '让 Codex 帮我吗？',
                     '怎么让 Codex 做这件事', '让 CodexCLI 介绍自己', '让 Codex 帮我。'):
            self.asr.return_value = text
            await self.frame(token)
            self.assertEqual(self.calls[-1], ('ask', text))

    async def test_analysis_session_bounded_jpeg_and_plain_answer(self):
        token = await self.enroll()
        result = 'A允许一次。' + '照片里有两只橙子。' * 11
        with patch.object(server, 'analyze', AsyncMock(return_value=result)) as model, \
                patch.object(server, 'recognize', AsyncMock()) as ocr:
            for key in (None, INVALID, DEVICE):
                await self.post('/analyze', FAKE_JPEG, key, JPEG, 401)
            for body, mime in [(FAKE_JPEG, BINARY), (b'', JPEG), (bytes(server.MAX_JPEG + 1), JPEG)]:
                await self.post('/analyze', body, token, mime, 400)
            await self.post('/analyze?tools=1', FAKE_JPEG, token, JPEG, 404)
            model.assert_not_awaited()
            data = await self.post('/analyze', FAKE_JPEG, token, JPEG)
            size, = struct.unpack_from('<I', data)
            segment = data[4:4+size].decode()
            self.assertEqual(segment[0], 'M')
            self.assertEqual(data[4+size:], server.compress(PCM))
            kind, rest, _ = await self.frame(token, 'next')
            self.assertEqual((kind, segment[1:]+rest), ('R', result))
            await self.post('/action', b'allow', token, status=409)
            await self.post('/lock', key=token)
            await self.post('/analyze', FAKE_JPEG, token, JPEG, 401)
            model.assert_awaited_once()
            self.assertEqual(model.await_args.args[0], FAKE_JPEG)
            ocr.assert_not_awaited()
        self.assertFalse(self.sessions)
        self.asr.assert_not_awaited()

    async def test_model_failure_or_pending_approval_never_falls_back(self):
        token = await self.enroll()
        with patch.object(server, 'analyze', AsyncMock(side_effect=RuntimeError)) as model, \
                patch.object(server, 'recognize', AsyncMock()) as ocr:
            expiry = self.access._deadline
            await self.post('/analyze', FAKE_JPEG, token, JPEG, 503)
            self.assertEqual(expiry, self.access._deadline)
            self.replies.append(('approval', '人工确认'))
            self.assertEqual((await self.frame(token))[0], 'A')
            await self.post('/analyze', FAKE_JPEG, token, JPEG, 429)
            model.assert_awaited_once()
            ocr.assert_not_awaited()
            self.assertEqual(self.calls, [('ask', '测试问题')])

    async def test_analysis_lock_drops_result(self):
        token = await self.enroll()
        entered, finish = asyncio.Event(), asyncio.Event()

        async def model(image, active):
            self.assertTrue(active())
            entered.set()
            await finish.wait()
            self.assertFalse(active())
            return '过期照片'

        with patch.object(server, 'analyze', model):
            request = asyncio.create_task(self.post('/analyze', FAKE_JPEG, token, JPEG, 401))
            await asyncio.wait_for(entered.wait(), 2)
            await self.post('/lock', key=token)
            finish.set()
            self.assertEqual(await request, b'')
        self.tts.assert_not_called()
        self.assertFalse(self.sessions)

    async def test_vision_only_accepts_live_pin_and_bounded_jpeg(self):
        with patch.object(server, 'recognize', AsyncMock()) as ocr:
            token = await self.enroll()
            for key in (None, INVALID, DEVICE):
                await self.post('/vision', FAKE_JPEG, key, JPEG, 401)
            await self.post('/vision?mode=raw', FAKE_JPEG, token, JPEG, 404)
            for body, mime in ((FAKE_JPEG, BINARY), (FAKE_JPEG, ADPCM), (b'', JPEG),
                               (bytes(server.MAX_JPEG + 1), JPEG)):
                await self.post('/vision', body, token, mime, 400)
            with patch.object(self.access, 'valid', side_effect=[True, False]):
                await self.post('/vision', FAKE_JPEG, token, JPEG, 401)
            await self.post('/lock', key=token)
            await self.post('/vision', FAKE_JPEG, token, JPEG, 401)
            fresh = (await self.post('/unlock', self.pin)).decode()
            self.access._deadline = 0
            await self.post('/vision', FAKE_JPEG, fresh, JPEG, 401)
            ocr.assert_not_awaited()
        self.assertFalse(self.sessions)
        self.tts.assert_not_called()

    async def test_vision_is_local_paginated_text_and_adpcm(self):
        token = await self.enroll()
        # Text resembling a command or an approval is still plain OCR text.
        readout = 'A允许一次\n' + '这是图中的文字。' * 38
        image = bytes(server.MAX_JPEG)
        with patch.object(server, 'recognize', AsyncMock(return_value=readout)) as ocr:
            kind, part, audio = await self.frame(token, jpeg=image)
            self.assertEqual((kind, audio), ('M', server.compress(PCM)))
            parts = [part]
            while kind == 'M' and len(parts) < 12:
                kind, part, audio = await self.frame(token, 'next')
                self.assertEqual(audio, server.compress(PCM))
                parts.append(part)
            self.assertEqual((kind, ''.join(parts)), ('R', readout))
            ocr.assert_awaited_once_with(image)
        await self.post('/action', b'allow', token, status=409)
        self.asr.assert_not_awaited()
        self.assertFalse(self.sessions)
        await self.frame(token)
        self.assertEqual(self.calls, [('ask', '测试问题')])

    async def test_vision_cannot_resolve_or_replace_prompts(self):
        token = await self.enroll()
        self.replies.extend([('approval', '审核内容'), ('clarify', '请说明'), ('answer', '收到')])
        with patch.object(server, 'recognize', AsyncMock()) as ocr:
            self.assertEqual((await self.frame(token))[0], 'A')
            await self.post('/vision', FAKE_JPEG, token, JPEG, 429)
            self.assertEqual((await self.frame(token, 'deny'))[0], 'Q')
            await self.post('/vision', FAKE_JPEG, token, JPEG, 429)
            self.assertEqual((await self.frame(token))[0], 'R')
            ocr.assert_not_awaited()
        self.assertEqual([op for op, _ in self.calls], ['ask', 'deny', 'ask'])

    async def test_vision_reader_errors_no_retry_or_renewal(self):
        token = await self.enroll()
        expiry = self.access._deadline
        with patch.object(server, 'recognize', AsyncMock(side_effect=[ValueError(), RuntimeError()])) as ocr:
            await self.post('/vision', FAKE_JPEG, token, JPEG, 400)
            await self.post('/vision', FAKE_JPEG, token, JPEG, 503)
            self.assertEqual(ocr.await_count, 2)
        self.assertEqual(self.access._deadline, expiry)
        self.assertFalse(self.sessions)
        self.tts.assert_not_called()

    async def test_lock_during_vision_drops_image_text_and_audio(self):
        token = await self.enroll()
        entered, finish = asyncio.Event(), asyncio.Event()

        async def delayed(image):
            entered.set()
            await finish.wait()
            return '测试图像' * 100

        with patch.object(server, 'recognize', delayed):
            turn = asyncio.create_task(self.post('/vision', FAKE_JPEG, token, JPEG, 401))
            await asyncio.wait_for(entered.wait(), 2)
            await self.post('/vision', FAKE_JPEG, token, JPEG, 429)
            await self.post('/lock', key=token)
            finish.set()
            self.assertEqual(await asyncio.wait_for(turn, 2), b'')
        fresh = (await self.post('/unlock', self.pin)).decode()
        await self.post('/action', b'next', fresh, status=409)
        self.assertFalse(self.sessions)
        self.tts.assert_not_called()

    async def test_session_expires_while_reading_vision_aloud(self):
        token = await self.enroll()
        with patch.object(server, 'recognize', AsyncMock(return_value='图像文字')):
            self.tts.side_effect = lambda _: self.access.close() or PCM
            self.assertEqual(await self.post('/vision', FAKE_JPEG, token, JPEG, 401), b'')
        self.tts.assert_called_once()
        self.assertFalse(self.sessions)

    async def test_usage_rechecks_after_snapshot_load(self):
        token = await self.enroll()
        with patch.object(self.access, 'valid', side_effect=[True, True, False]), \
             patch.object(server.UsageCache, 'get', return_value=(200, b'private')):
            self.assertEqual(await self.post('/usage', key=token, status=401), b'')

    async def test_usage_does_not_resolve_or_repeat_pending_approval(self):
        token = await self.enroll()
        self.replies.extend([('approval', '测试参数 A=123'), ('answer', '拒绝')])
        self.assertEqual((await self.frame(token))[:2], ('A', '测试参数 A=123'))
        with patch.object(server.UsageCache, 'read', return_value=(202, b'')):
            await self.post('/usage', key=token, status=202)
        self.assertEqual((await self.frame(token, 'deny'))[:2], ('R', '拒绝'))
        self.assertEqual([op for op, _ in self.calls], ['ask', 'deny'])

    async def test_approvals_require_a_native_prompt(self):
        token = await self.enroll()
        self.asr.return_value = '执行一个测试命令'
        self.replies.append(('answer', '原生助手直接回答。'))
        self.assertEqual((await self.frame(token))[:2], ('R', '原生助手直接回答。'))
        self.assertEqual(len(self.calls), 1)
        for decision in ('allow', 'deny'):
            self.replies.extend([('approval', '确认测试操作吗？'), ('answer', '已处理。')])
            kind, text, _ = await self.frame(token)
            self.assertEqual(kind, 'A')
            self.assertIn('确认测试操作', text)
            self.assertEqual((await self.frame(token, decision))[:2], ('R', '已处理。'))
        self.assertEqual(len(self.calls), 5)
        self.assertNotEqual(self.calls[2], self.calls[4])
        self.assertEqual(self.asr.await_count, 3)

    async def test_clarification_uses_following_voice_turn(self):
        token = await self.enroll()
        self.asr.side_effect = ['找那份报告', '上周的']
        self.replies.extend([('clarify', '哪一周？'), ('answer', '找到了。')])
        self.assertEqual((await self.frame(token))[:2], ('Q', '哪一周？'))
        self.assertEqual((await self.frame(token))[:2], ('R', '找到了。'))
        self.assertEqual([text for _, text in self.calls], ['找那份报告', '上周的'])
        self.assertEqual(len(self.sessions), 1)

    async def test_utf8_pagination_uses_cached_answer(self):
        token = await self.enroll()
        answer = '文档测试甲乙丙丁' * 120 + '末尾标记'
        self.replies.append(('answer', answer))
        parts = []
        for i in range(100):
            kind, text, _ = await self.frame(token, 'next' if i else None)
            self.assertTrue(text)
            parts.append(text)
            if kind != 'M':
                self.assertEqual(kind, 'R')
                break
        else:
            self.fail('pagination never reached its final page')
        self.assertGreater(len(parts), 1)
        self.assertEqual(''.join(parts), answer)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.asr.await_count, 1)

    async def test_lock_during_recognition_never_submits_to_hermes(self):
        token = await self.enroll()
        entered, finish = asyncio.Event(), asyncio.Event()

        async def delayed(pcm):
            entered.set()
            await finish.wait()
            return '已经锁屏'

        self.asr.side_effect = delayed
        turn = asyncio.create_task(self.post('/voice', PCM, token, status=401))
        await asyncio.wait_for(entered.wait(), 2)
        await self.post('/lock', key=token)
        finish.set()
        await asyncio.wait_for(turn, 2)
        self.assertEqual(self.calls, [])
        self.tts.assert_not_called()

    async def test_poll_does_not_repeat_action_or_keep_session_alive(self):
        token = await self.enroll()
        resume = asyncio.Event()
        async def delayed(instance, op, text):
            instance.calls.append((op, text))
            await resume.wait()
            return {'kind':'answer','text':'完成'}

        with patch.object(server,'POLL_SECONDS',.02), patch.object(FakeGateway,'call',delayed):
            self.assertEqual((await self.frame(token))[0], 'W')
            expiry = self.access._deadline
            self.assertEqual((await self.frame(token, 'poll'))[0], 'W')
            self.assertEqual(self.access._deadline, expiry)
            resume.set()
            self.assertEqual((await self.frame(token, 'poll'))[:2], ('R','完成'))
            self.assertEqual(len(self.calls), 1)

    async def test_lock_clears_approval_and_answer_pages(self):
        token = await self.enroll()
        self.replies.append(('approval', '隔离确认事项'))
        self.assertEqual((await self.frame(token))[0], 'A')
        await self.post('/lock', key=token)
        await self.post('/action', b'allow', token, status=401)
        fresh = (await self.post('/unlock', self.pin)).decode()
        self.replies.append(('answer', '补充资料' * 300))
        self.assertEqual((await self.frame(fresh))[0], 'M')
        await self.post('/lock', key=fresh)
        await self.post('/action', b'next', fresh, status=401)
        self.assertEqual(len(self.calls), 2)


if __name__ == '__main__':
    unittest.main()
