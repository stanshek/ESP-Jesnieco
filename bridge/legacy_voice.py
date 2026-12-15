"""Retired 1.0.1 phone protocol. Isolated regression tests only. No server entry point."""
import asyncio
import audioop
from collections import deque
import hmac
import re
import struct
import threading
import time
from aiohttp import web
from voice_server import (ADPCM, MAX_INPUT, MAX_SPEECH, RATE, device_key, transcribe,
                          speak, reply, compress)

IDLE_SECONDS = 300

class Bridge:
    def __init__(self,core,access=None):
        self.access = access
        self.core = core
        self.lock=asyncio.Lock()
        self.usage = deque()
        self.session_lock = threading.Lock()
        self.deadline = 0.
        self.expiry = None
        self.closed = False
        self.probes=deque()

    def _clear_locked(self):
        if self.expiry is not None:
            self.expiry.cancel()
            self.expiry = None
        self.core.reset()

    def _expire(self):
        # Timer.cancel cannot stop a callback already queued on the session lock.
        # Only the timer for the last *successful* turn may clear the history.
        with self.session_lock:
            if self.expiry is threading.current_thread():
                self._clear_locked()

    def _ask(self, prompt):
        # This entire transaction runs off the event loop. A disconnected client
        # can cancel its await but cannot strand a newly completed turn without a timer.
        with self.session_lock:
            if self.closed:
                raise RuntimeError('Bridge closed')
            if self.expiry is not None and time.monotonic() >= self.deadline:
                self._clear_locked()
            try:
                answer = self.core.ask(prompt)
                if not answer or not answer.strip():
                    raise ValueError('Empty reply')
            except Exception:
                # Keep the previous deadline on failure, never extend it.
                if self.expiry is None or time.monotonic() >= self.deadline:
                    self._clear_locked()
                raise
            if self.expiry is not None:
                self.expiry.cancel()
            self.deadline = time.monotonic() + IDLE_SECONDS
            try:
                self.expiry = threading.Timer(IDLE_SECONDS, self._expire)
                self.expiry.daemon = True
                self.expiry.start()
            except Exception:
                self._clear_locked()
                raise
            return answer

    def _close(self):
        with self.session_lock:
            self.closed = True
            self._clear_locked()

    async def cleanup(self, app):
        await asyncio.to_thread(self._close)

    @staticmethod
    def admit(timestamps,limit,window=60):
        now=time.monotonic()
        while timestamps and timestamps[0]<now-window:
            timestamps.popleft()
        if len(timestamps)>=limit:
            return False
        timestamps.append(now)
        return True

    async def personal(self,request,g,prompt,deadline):
        from owner_runtime import ask
        cancel=threading.Event()
        task=asyncio.create_task(asyncio.to_thread(ask,self.access,g,prompt,cancel,deadline))
        transport=request.transport
        try:
            while not task.done():
                if transport is None or transport.is_closing() or not self.access.valid(g):
                    cancel.set()
                await asyncio.wait((task,),timeout=0.25)
            return task.result()
        finally:
            cancel.set()

    async def receive(self,request):
        # Firmware gives the whole exchange 120s. Reserve time for TTS and transfer.
        deadline=time.monotonic()+92
        path=request.raw_path
        if request.method!='POST' or path not in ('/check','/voice'):
            return reply(404)
        supplied=request.headers.getall('Authorization',[])
        if len(supplied)!=1 or not re.fullmatch(r'Bearer [0-9a-f]{64}',supplied[0]):
            return reply(401)
        try:
            if not hmac.compare_digest(supplied[0][7:],device_key()):
                return reply(401)
        except (OSError,ValueError):
            return reply(503)
        if request.headers.get('Content-Encoding') or request.headers.get('Transfer-Encoding'):
            return reply(400)
        size=request.content_length
        if path=='/check':
            if size not in (0,None):
                return reply(400)
            if not self.admit(self.probes,20):
                return reply(429)
            return reply(200,b'ok')
        packed = request.content_type == ADPCM
        if size is None or request.content_type not in (ADPCM, 'application/octet-stream'):
            return reply(400)
        decoded_size = size * 4 if packed else size
        if decoded_size < 8000 or decoded_size % 2 or decoded_size > MAX_INPUT:
            return reply(400)
        if self.lock.locked() or self.session_lock.locked() or not self.admit(self.usage,10):
            return reply(429)
        async with self.lock:
            # Bind to the grant at request admission, never upgrade a queued recording.
            grant=self.access.grant() if self.access else None
            try:
                pcm=await asyncio.wait_for(request.read(),22)
                if len(pcm)!=size:
                    return reply(400)
                if packed:
                    pcm=audioop.adpcm2lin(pcm,2,None)[0]
                if max(abs(i) for i in memoryview(pcm).cast('h')[::8])<70:
                    return reply(422)
                try:
                    prompt=await transcribe(pcm)
                except ValueError:
                    return reply(422)
                if grant is not None:
                    from owner_runtime import REVOKED
                    answer=await self.personal(request,grant,prompt,deadline)
                    if not self.access.valid(grant):
                        answer=REVOKED
                else:
                    answer=await asyncio.to_thread(self._ask,prompt)
                text=answer.strip()[:80]
                encoded=text.encode('utf-8')
                try:
                    audio=await asyncio.to_thread(speak,text)
                    if packed:
                        audio=compress(audio)
                except Exception:
                    audio=b''
                if grant is not None and not self.access.valid(grant) and text!=REVOKED:
                    encoded=REVOKED.encode()
                    audio=b''
                return reply(200,struct.pack('<I',len(encoded))+encoded+audio)
            except (asyncio.TimeoutError,TimeoutError):
                return reply(504)
            except Exception:
                return reply(502)

async def expire_grants(access):
    while True:
        await asyncio.sleep(1)
        access.grant()

def make_app(core,access=None):
    app=web.Application(client_max_size=MAX_INPUT+1,handler_args={'auto_decompress':False})
    bridge = Bridge(core,access)
    if access is not None:
        async def lifetime(app):
            task=asyncio.create_task(expire_grants(access))
            yield
            with access.cv:
                access._end()
            task.cancel()
            await asyncio.gather(task,return_exceptions=True)
        app.cleanup_ctx.append(lifetime)
        app.router.add_route('*','/owner',access.http)
    app.router.add_route('*','/{tail:.*}',bridge.receive)
    app.on_cleanup.append(bridge.cleanup)
    return app
