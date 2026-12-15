import os,sys,struct,asyncio
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from multidict import CIMultiDict
from pathlib import Path
import legacy_voice as server
from aiohttp.test_utils import TestClient,TestServer

class Fake:
    def ask(self,x):
        assert '15' in x or '十五' in x
        return '十五加二十七等于四十二。'
    def reset(self):
        pass

def check_result(data):
    length=struct.unpack('<I',data[:4])[0]
    text=data[4:4+length].decode()
    pcm=data[4+length:]
    assert ('42' in text or '四十二' in text) and 1000<len(pcm)<=server.MAX_SPEECH
    print('expected answer received, speech',len(pcm)//32,'ms')
    return pcm

def test_audio():
    return (Path(__file__).resolve().parents[1] /
            'firmware/components/app_assistant/selftest.pcm').read_bytes()

async def run(real):
    if real:
        from hermes_core import HermesCore
        core=HermesCore()
    else:
        core=Fake()
    async with TestClient(TestServer(server.make_app(core))) as client:
        headers={'Authorization':'Bearer '+server.device_key()}
        for method,path,valid,status,body in [
            ('POST','/voice',False,401,b'bad'),
            ('GET','/v1/models',True,404,b''),
            ('POST','/v1/chat/completions',True,404,b''),
            ('POST','/admin',True,404,b''),
            ('GET','/check',True,404,b''),
            ('POST','/check',False,401,b''),
            ('POST','/check?x=1',True,404,b''),
            ('POST','/check',True,200,b''),
            ('POST','/voice',True,400,b'short'),
            ('POST','/voice',True,422,bytes(16000)),
            ('POST','/voice',True,400,bytes(480002))]:
            async with client.request(method,path,headers=headers if valid else {'Authorization':'Bearer '+'0'*64},data=body) as r:
                assert r.status==status,(path,r.status,status)
                await r.read()
        print('auth, methods, route isolation, length, silence OK')
        async with client.post('/voice',headers=headers,data=test_audio()) as r:
            assert r.status==200,r.status
            pcm=check_result(await r.read())
        for _ in range(8):
            assert (await client.post('/voice',headers=headers,data=bytes(16000))).status==422
        assert (await client.post('/voice',headers=headers,data=bytes(16000))).status==429
        print('rate limit OK')
        if real: core.close()

class CompressionTests(unittest.IsolatedAsyncioTestCase):
    async def test_compressed(self):
        self.enterContext(patch.object(server, "device_key", return_value="c" * 64))
        sample = server.compress(test_audio())
        self.assertEqual(len(sample), (len(test_audio())+3)//4)
        with patch.object(server,'transcribe',new=AsyncMock(return_value='15+27')) as asr, patch.object(server,'speak',return_value=test_audio()):
            async with TestClient(TestServer(server.make_app(Fake()))) as client:
                headers = {'Authorization':'Bearer '+server.device_key(), 'Content-Type':server.ADPCM}
                for data, status in [(b'123',400), (bytes(120001),400), (bytes(2000),422), (sample,200)]:
                    async with client.post('/voice',headers=headers,data=data) as r:
                        self.assertEqual(r.status, status)
                        result = await r.read()
                self.assertEqual(asr.call_count,1)
                self.assertEqual(len(asr.call_args.args[0]),len(sample)*4)
                length=struct.unpack('<I',result[:4])[0]
                self.assertIn('四十二',result[4:4+length].decode())
                self.assertEqual(result[4+length:],sample)

class _ManualTimer(threading.Timer):
    """Let the test start the real callback thread at an exact point in a turn."""
    def __init__(self, interval, function):
        super().__init__(interval, function)
        self.trigger = threading.Event()
        self.entered = threading.Event()

    def cancel(self):
        super().cancel()
        self.trigger.set()

    def run(self):
        if self.trigger.wait(5) and not self.finished.is_set():
            self.entered.set()
            self.function()


class SessionLifetimeTests(unittest.IsolatedAsyncioTestCase):
    """No real credentials, HTTP listeners, audio, model or device needed."""

    async def asyncSetUp(self):
        self.clock = 1000.
        self.started = threading.Event()
        self.resume = threading.Event()
        self.remembered = []
        self.resets = []
        self.failure = None
        self.slow = False
        self.bridge = server.Bridge(SimpleNamespace(ask=self.ask, reset=self.reset))
        for name, value in (
            ('device_key', lambda: 'a' * 64),
            ('transcribe', AsyncMock(return_value='hello')),
            ('speak', lambda _: b''),
            ('time', SimpleNamespace(monotonic=lambda: self.clock)),
        ):
            self.enterContext(patch.object(server, name, value))
        self.enterContext(patch.object(server.threading, 'Timer', _ManualTimer))

    async def asyncTearDown(self):
        self.resume.set()
        await self.bridge.cleanup(None)

    def ask(self, text):
        self.remembered.append(text)
        if self.slow:
            self.started.set()
            if not self.resume.wait(3):
                raise AssertionError('worker stalled')
        if self.failure:
            raise self.failure
        return 'ok'

    def reset(self):
        self.resets.append(threading.get_ident())
        self.remembered.clear()

    async def post(self, path='/voice'):
        pcm = b'\x00\x01' * 5000 if path == '/voice' else b''
        request = SimpleNamespace(
            raw_path=path, method='POST', content_length=len(pcm),
            content_type='application/octet-stream', read=AsyncMock(return_value=pcm),
            headers=CIMultiDict(Authorization='Bearer ' + 'a' * 64),
        )
        return (await self.bridge.receive(request)).status

    async def fire(self, timer):
        timer.trigger.set()
        self.assertTrue(await asyncio.to_thread(timer.entered.wait, 1))

    async def finish(self, timer):
        await asyncio.to_thread(timer.join, 1)
        self.assertFalse(timer.is_alive())

    async def test_old_timer_during_slow_ask_neither_blocks_nor_erases_new_turn(self):
        self.assertEqual(await self.post(), 200)
        old = self.bridge.expiry
        self.clock += server.IDLE_SECONDS - 1
        self.slow = True
        turn = asyncio.create_task(self.post())
        self.assertTrue(await asyncio.to_thread(self.started.wait, 1))
        self.clock += 2
        await self.fire(old)
        self.assertEqual(await asyncio.wait_for(self.post('/check'), 0.5), 200)
        self.assertEqual(await self.post(), 429)
        self.assertFalse(self.resets)
        self.resume.set()
        self.assertEqual(await turn, 200)
        await self.finish(old)
        self.assertEqual(self.remembered, ['hello', 'hello'])
        fresh = self.bridge.expiry
        self.assertIsNot(fresh, old)
        await self.fire(fresh)
        await self.finish(fresh)
        self.assertFalse(self.remembered)
        self.assertNotIn(threading.get_ident(), self.resets)

    async def test_timeout_never_extends_old_deadline(self):
        self.assertEqual(await self.post(), 200)
        old, deadline = self.bridge.expiry, self.bridge.deadline
        self.clock += 12
        self.failure = TimeoutError()
        self.assertEqual(await self.post(), 504)
        self.assertIs(self.bridge.expiry, old)
        self.assertEqual(self.bridge.deadline, deadline)
        self.clock = deadline
        await self.fire(old)
        await self.finish(old)
        self.assertFalse(self.remembered)

    async def test_error_crossing_expiry_and_first_failure_clear_state(self):
        self.assertEqual(await self.post(), 200)
        old = self.bridge.expiry
        self.slow = True
        self.failure = RuntimeError()
        turn = asyncio.create_task(self.post())
        self.assertTrue(await asyncio.to_thread(self.started.wait, 1))
        self.clock += server.IDLE_SECONDS
        await self.fire(old)
        self.resume.set()
        self.assertEqual(await turn, 502)
        await self.finish(old)
        self.assertIsNone(self.bridge.expiry)
        self.assertFalse(self.remembered)
        self.assertEqual(await self.post(), 502)
        self.assertFalse(self.remembered)

    async def test_disconnected_client_still_expires_and_refuses_overlap(self):
        self.slow = True
        turn = asyncio.create_task(self.post())
        self.assertTrue(await asyncio.to_thread(self.started.wait, 1))
        turn.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await turn
        self.assertEqual(await self.post(), 429)
        self.resume.set()
        def wait_until_done():
            with self.bridge.session_lock:
                return self.bridge.expiry
        timer = await asyncio.wait_for(asyncio.to_thread(wait_until_done), 1)
        await self.fire(timer)
        await self.finish(timer)
        self.assertFalse(self.remembered)

    async def test_late_timer_is_checked_at_turn_start_and_cleanup_cancels_it(self):
        self.assertEqual(await self.post(), 200)
        self.clock += server.IDLE_SECONDS + 1
        self.assertEqual(await self.post(), 200)
        self.assertEqual(self.remembered, ['hello'])
        timer = self.bridge.expiry
        await self.bridge.cleanup(None)
        await self.finish(timer)
        self.assertFalse(self.remembered)
        self.assertIsNone(self.bridge.expiry)
        self.assertNotIn(threading.get_ident(), self.resets)


if __name__=='__main__':
    os.umask(0o077)
    asyncio.run(run('--real' in sys.argv))
