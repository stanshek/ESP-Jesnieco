"""Device PIN, speech, local reports and images. Only voice invokes Hermes."""
import asyncio
import audioop
from contextlib import suppress
import hmac
import json
import os
from pathlib import Path
import re
import struct
import time

from aiohttp import web

from voice_server import (STATE, PORT, MAX_INPUT, ADPCM, transcribe, speak, compress,
                          device_key, reply)
from pin_access import PinAccess, _exclusive, _read
from team_status import TeamCache
from work_center import CenterCache
from token_usage import UsageCache
from camera_text import MAX_JPEG, analyze, recognize

BINARY = 'application/octet-stream'
POLL_SECONDS = 4
TURN_HEADER = 'X-Jesnieco-Turn'
RESUME_SECONDS = 30 * 60
PHOTO_ROUTES = {'/vision', '/analyze'}
SESSION_ROUTES = {'/lock', '/pause', '/action', '/voice', '/usage', '/team', '/center', '/brief'} | PHOTO_ROUTES
ROUTES = {'/check', '/unlock', '/enroll'} | SESSION_ROUTES
MAX_TEXT = 1024
MAX_SPOKEN = 82
BRIEF_QUERIES = {'工作简报', '汇报任务进度', 'ai工作简报'}


def asks_for_brief(text):
    # Only complete utterances. Extra words must retain their normal meaning.
    query = re.sub(r'\s+', '', text).rstrip('。，！？,.!?').casefold()
    return query in BRIEF_QUERIES


def voice_prompt(text):
    """Give native Hermes delegation constraints only for an explicit request."""
    request = re.fullmatch(r'\s*(?:请\s*)?让\s*(codex|claude\s*code)(?![a-z0-9_])'
                           r'[\s,，]*([^\s,，].*)', text, re.IGNORECASE)
    if not request:
        return text
    task = request[2].strip().rstrip('。.!！').strip()
    if not task or task in ('帮我', '帮忙') or task.endswith(('吗', '？', '?')):
        return text
    target = 'Codex' if request[1].casefold() == 'codex' else 'Claude Code'
    return (
        f'用户请求把任务委派给 {target}。先核实本机是否有可用且获准的委派途径。'
        '范围或目标不清时先澄清。遵守原生权限和审批流程，不得绕过审批或代替用户批准。'
        '禁止把语音识别文本直接当作命令运行，禁止自动转发给外部服务。'
        '仅凭实际回执报告已派发或已完成，无法核实时如实说明。\n'
        '用户语音转写（JSON 字符串）\n' + json.dumps(text, ensure_ascii=False)
    )


class NativeClient:
    """One private CLI connection. A resumed turn retains its original pipes."""
    def __init__(self):
        self.proc = None
        self.closed = False
        self.submitted = None

    async def call(self, op, text=''):
        if self.closed:
            raise ConnectionError
        if self.proc is None:
            home = Path.home()
            python = home / '.hermes/hermes-agent/venv/bin/python'
            script = Path(__file__).resolve().with_name('native_gateway.py')
            env = {k: os.environ[k] for k in ('HOME','USER','LOGNAME','PATH','LANG','TMPDIR') if k in os.environ}
            self.proc = await asyncio.create_subprocess_exec(
                str(python), '-I', '-B', str(script), cwd=home, env=env,
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL, limit=8 * 1024**2)
        if self.closed:
            await self.close()
            raise ConnectionError
        command = {'op': op}
        if op == 'ask':
            command['text'] = text
        self.proc.stdin.write(json.dumps(command).encode() + b'\n')
        self.submitted = asyncio.current_task()
        await self.proc.stdin.drain()
        message = await self.proc.stdout.readline()
        if not message:
            raise ConnectionError
        result = json.loads(message)
        if (not isinstance(result, dict) or result.get('kind') not in ('answer','approval','clarify','error')
                or not isinstance(result.get('text'), str)):
            raise ConnectionError
        return result

    async def close(self):
        self.closed = True
        p, self.proc = self.proc, None
        if p is None or p.returncode is not None:
            return
        with suppress(OSError, RuntimeError):
            p.stdin.write(b'{"op":"close"}\n')
            p.stdin.close()
        try:
            await asyncio.wait_for(p.wait(), 3)
        except asyncio.TimeoutError:
            with suppress(ProcessLookupError):
                p.kill()
            await p.wait()


class Dialogue:
    def __init__(self, gateway_factory, generation):
        self.generation = generation
        self.gateway_factory = gateway_factory
        self.client = None
        self.task = None
        self.pending = ''
        self.tail = ''
        self.closed = False
        self.forget_turn()

    def forget_turn(self):
        self.ticket = ''
        self.first = None
        self.resumed = False

    def matches(self, ticket):
        return bool(ticket and not self.closed and hmac.compare_digest(self.ticket, ticket))

    def resumable(self):
        # A native child still starting up has not received the utterance.
        sent = self.task is not None and getattr(self.client, 'submitted', self.task) is self.task
        return bool(self.ticket and not self.closed and (self.first or sent))

    async def close(self):
        self.closed = True
        self.forget_turn()
        self.tail = self.pending = ''
        # Let the child cancel a pending native request before discarding the pipes.
        if self.client:
            await self.client.close()
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)

    def segment(self):
        part = self.tail[:MAX_SPOKEN]
        if len(part) < len(self.tail):
            cut = max(part.rfind(c) for c in '。！？\n；，. ')
            if cut >= MAX_SPOKEN // 2:
                part = part[:cut + 1]
        self.tail = self.tail[len(part):]
        return ('M' if self.tail else 'Q' if self.pending == 'clarify' else 'R'), part

    async def turn(self, op, text='', ticket=''):
        if self.closed:
            raise ConnectionError
        if op == 'resume':
            if self.first:
                return self.first
            op = 'poll'
        if op == 'next':
            if not self.tail:
                raise ValueError
            self.forget_turn()
            return self.segment()
        if op == 'poll':
            if self.task is None:
                raise ValueError
        else:
            if self.task is not None or ((op in ('allow', 'deny')) != (self.pending == 'approval')):
                raise ValueError
            if op == 'ask':
                self.forget_turn()
                self.ticket = ticket
            # An explicit decision consumes the approval. A later resume can
            # observe its result but never replay the decision or the prompt.
            self.first = None
            self.pending = self.tail = ''
            if self.client is None:
                self.client = self.gateway_factory()
            self.task = asyncio.create_task(self.client.call(op, text))
        generation, task = self.generation, self.task
        done, _ = await asyncio.wait([task], timeout=POLL_SECONDS)
        # A request from the old PIN may still be inside wait() after the same
        # pipe has been claimed. Only the new owner may consume the result.
        if not done or self.closed or generation != self.generation or self.task is not task:
            return 'W', 'Hermes 正在处理'
        self.task = None
        response = task.result()
        kind, content = response['kind'], response['text']
        if kind == 'approval':
            # Never truncate an operation or narrate its arguments. A model answer
            # cannot request approval by imitating text: only a native event can.
            if (not content.strip() or '\x00' in content
                    or len(content.encode()) + 1 > MAX_TEXT):
                await self.close()
                return 'R', '完整审批内容无法显示，已停止本次请求。请在 Bridge 核对。'
            self.pending = kind
            return 'A', content
        if kind == 'error':
            await self.close()
        self.pending = 'clarify' if kind == 'clarify' else ''
        self.tail = content.replace('\x00', ' ') or 'Hermes 本次没有返回文字。'
        return self.segment()


class Bridge:
    def __init__(self, access, gateway_factory):
        self.access = access
        self.gateway_factory = gateway_factory
        self.dialogue = None
        self.paused = None
        self.binding = None
        self.credentials = asyncio.Lock()
        self.busy_generation = None
        self.busy = asyncio.Lock()
        self.usage = UsageCache()
        self.team = TeamCache()
        self.center = CenterCache(access._state)

    def credential_binding(self, expected_key=None):
        """Use the verifier identity, never the PIN, session token or failure count."""
        try:
            with _exclusive(self.access._state) as directory:
                record = _read(directory)
                if not record or record.get('armed'):
                    return None
                verifier = (record['salt'] + record['digest']).encode()
            key = device_key()
            if expected_key is not None and not hmac.compare_digest(key, expected_key):
                return None
            return hmac.digest(key.encode(), verifier, 'sha256')
        except (OSError, ValueError, OverflowError, RecursionError):
            return None

    async def discard_paused(self):
        paused, self.paused = self.paused, None
        if paused:
            await paused.close()

    async def binding_valid(self):
        if self.binding and self.binding == await asyncio.to_thread(self.credential_binding):
            return True
        self.access.close()
        self.binding = None
        await self.retire(hard=True)
        return False

    async def retire(self, hard=False):
        """Called under credentials. Only the most recent native turn can survive."""
        current = self.dialogue
        if current and (hard or current.closed or current.generation != self.access.generation):
            self.dialogue = None
            if not hard and self.binding and current.resumable():
                # Revoke the old handler's right to consume task.result() before
                # yielding. Time asleep cannot extend the recovery window.
                current.generation = None
                await self.discard_paused()
                self.paused = current
                self.until = min(time.monotonic(), current.idle) + RESUME_SECONDS
                self.wall_until = min(time.time(), current.wall_idle) + RESUME_SECONDS
            else:
                await current.close()
        if self.paused and (hard or time.monotonic() >= self.until or time.time() >= self.wall_until):
            await self.discard_paused()

    async def lifetime(self, app):
        async def expire():
            while True:
                await asyncio.sleep(1)
                async with self.credentials:
                    await self.retire()
                    if self.paused or (self.dialogue and self.dialogue.ticket):
                        await self.binding_valid()
        watcher = asyncio.create_task(expire())
        try:
            yield
        finally:
            watcher.cancel()
            await asyncio.gather(watcher, return_exceptions=True)
            self.access.close()
            await self.retire(hard=True)
            await self.usage.close()
            await self.team.close()
            await self.center.close()

    async def identity(self, route, body, device):
        async with self.credentials:
            if route == '/check':
                if body:
                    return reply(400)
                mode = await asyncio.to_thread(self.access.status)
                if mode != 200:
                    await self.retire(hard=True)
                if mode not in (200, 201):
                    return reply(403)
                return reply(200, b'new' if mode == 201 else b'ok')
            code, session = await asyncio.to_thread(self.access.unlock, body, route == '/enroll')
            if code == 200:
                binding = await asyncio.to_thread(self.credential_binding, device)
                changed = not binding or binding != self.binding or route == '/enroll'
                await self.retire(hard=changed)
                self.binding = binding
                if not binding:
                    self.access.close()
                    return reply(403)
            else:
                await self.retire(hard=code == 403)
            return reply(code, session.encode() if code == 200 else b'')

    async def spoken_reply(self, token, flag, response, packed):
        if not self.access.valid(token):
            return reply(401)
        recording = b''
        if flag not in ('A', 'W'):
            with suppress(Exception):
                pcm = await asyncio.to_thread(speak, response)
                recording = compress(pcm) if packed else pcm
        if not self.access.valid(token):
            return reply(401)
        encoded = (flag + response).encode()
        return reply(200, struct.pack('<I', len(encoded)) + encoded + recording)

    async def brief(self, token, packed):
        # Aggregate-only narration. Never put it in Hermes or its pagination buffer.
        try:
            summary = await self.team.brief()
        except Exception:
            return reply(503 if self.access.valid(token) else 401)
        if (not isinstance(summary, str) or not 1 <= len(summary) <= MAX_SPOKEN
                or not summary.strip() or not summary.isprintable()):
            return reply(503 if self.access.valid(token) else 401)
        return await self.spoken_reply(token, 'R', summary, packed)

    async def receive(self, req):
        route = req.raw_path
        if req.method != 'POST' or route not in ROUTES:
            return reply(404)
        credentials = req.headers.getall('Authorization', [])
        if len(credentials) != 1 or not re.fullmatch('Bearer [0-9a-f]{64}', credentials[0]):
            return reply(401)
        token = credentials[0][7:]
        try:
            if route in SESSION_ROUTES:
                if not self.access.valid(token):
                    return reply(401)
            elif not hmac.compare_digest(device_key(), token):
                return reply(401)
        except (OSError, ValueError, PermissionError):
            return reply(503)
        tickets = req.headers.getall(TURN_HEADER, [])
        if tickets and (len(tickets) != 1 or not re.fullmatch('[0-9a-f]{32}', tickets[0])):
            return reply(400)
        ticket = tickets[0] if tickets else ''
        photo = route in PHOTO_ROUTES
        limit = MAX_JPEG if photo else MAX_INPUT if route == '/voice' else 8 if route == '/center' else 6
        if ('Content-Encoding' in req.headers or 'Transfer-Encoding' in req.headers
                or req.content_length is None or req.content_length > limit):
            return reply(400)
        if photo and (len(req.headers.getall('Content-Type', [])) != 1
                      or req.content_type != 'image/jpeg' or req.content_length < 5):
            return reply(400)
        try:
            body = await asyncio.wait_for(req.read(), 20)
        except (asyncio.TimeoutError, OSError, web.HTTPRequestEntityTooLarge):
            return reply(400)
        if len(body) != req.content_length:
            return reply(400)
        if route not in SESSION_ROUTES:
            return await self.identity(route, body, token)
        if route == '/center':
            # Only the local, receipt-less inbox has a write operation. A view
            # cannot approve an action, start speech, or extend the PIN session.
            if len(body) not in (0, 8) or (body and not any(body)) or ticket:
                return reply(400)
            try:
                status, frame = await self.center.get(int.from_bytes(body, 'little'),
                                                      lambda: self.access.valid(token))
            except Exception:
                return reply(503 if self.access.valid(token) else 401)
            return reply(status, frame) if self.access.valid(token) else reply(401)
        if route in ('/usage', '/team'):
            if body:
                return reply(400)
            # The session may have expired or been revoked during req.read().
            # This branch never opens a dialogue or touches the idle deadline.
            if not self.access.valid(token):
                return reply(401)
            cache = self.usage if route == '/usage' else self.team
            try:
                status, frame = await cache.get()
            except Exception:
                return reply(503 if self.access.valid(token) else 401)
            if not self.access.valid(token):
                return reply(401)
            return reply(status, frame)
        if route in ('/lock', '/pause'):
            if body or (route == '/pause' and not ticket):
                return reply(400)
            async with self.credentials:
                if not self.access.lock(token):
                    return reply(401)
                current = self.dialogue or self.paused
                keep = route == '/pause' and current and current.matches(ticket)
                await self.retire(hard=not keep)
            return reply(200, b'ok')
        packed = photo or req.content_type == ADPCM or route == '/action'
        if route == '/brief':
            if body:
                return reply(400)
            op = 'brief'
        elif photo:
            op = 'vision'
        elif route == '/action':
            if body not in (b'allow', b'deny', b'next', b'poll', b'resume'):
                return reply(400)
            op = body.decode('ascii')
            if op == 'resume' and not ticket:
                return reply(400)
        else:
            n = len(body) * (4 if packed else 1)
            if req.content_type not in (ADPCM, BINARY) or not 8000 <= n <= MAX_INPUT or n % 2:
                return reply(400)
            op = 'ask'
        async with self.credentials:
            if (ticket or (self.dialogue and self.dialogue.ticket)) and not await self.binding_valid():
                return reply(401)
            if op != 'brief':
                await self.retire()
            if not self.access.valid(token):
                return reply(401)
            # Serialize local speech and native turns without constructing a
            # dialogue for a report. A revoked request cannot block a new PIN.
            generation = self.access.generation
            if self.busy_generation != generation:
                self.busy_generation = generation
                self.busy = asyncio.Lock()
            busy = self.busy
            dialogue = self.dialogue
            if busy.locked():
                return reply(429)
            if op == 'resume':
                if dialogue is None and self.paused and self.paused.matches(ticket):
                    # Only a fresh PIN generation may claim this in-memory pipe.
                    self.dialogue = dialogue = self.paused
                    self.paused = None
                    dialogue.generation = generation
                    dialogue.resumed = True
                elif not (dialogue and dialogue.resumed and dialogue.matches(ticket)):
                    return reply(409)
            elif op == 'ask':
                if ((dialogue and dialogue.matches(ticket)) or
                        (self.paused and self.paused.matches(ticket))):
                    return reply(409)
            elif route == '/action' and (not dialogue or (ticket and not dialogue.matches(ticket))):
                return reply(409)
        async with busy:
            if not self.access.valid(token, touch=op in ('ask', 'allow', 'deny', 'next')):
                return reply(401)
            if op == 'brief':
                if dialogue and (dialogue.task is not None or dialogue.pending or dialogue.tail):
                    return reply(429)
                return await self.brief(token, packed=True)
            text = ''
            if op == 'vision':
                # An image must never answer a native prompt or reach the agent.
                if dialogue and (dialogue.task is not None or dialogue.pending):
                    return reply(429)
                try:
                    if route == '/analyze':
                        text = await analyze(body, lambda: (not dialogue or not dialogue.closed)
                                             and self.access.valid(token))
                    else:
                        text = await recognize(body)
                except ValueError:
                    return reply(400)
                except Exception:
                    return reply(503 if self.access.valid(token) else 401)
            elif op == 'ask':
                pcm = audioop.adpcm2lin(body, 2, None)[0] if packed else body
                if max(abs(s) for s in memoryview(pcm).cast('h')[::8]) < 70:
                    return reply(422)
                try:
                    text = await transcribe(pcm)
                except ValueError:
                    return reply(422)
                except Exception:
                    return reply(502)
            if not self.access.valid(token, touch=op == 'vision') or (dialogue and dialogue.closed):
                return reply(401)
            # Pending questions must receive the exact transcript. Approval and
            # poll states still reject voice through Dialogue.turn as before.
            if op == 'ask' and not (dialogue and (dialogue.task is not None or dialogue.pending)):
                if asks_for_brief(text):
                    if dialogue and dialogue.tail:
                        return reply(429)
                    return await self.brief(token, packed)
                text = voice_prompt(text)
            if self.paused and op in ('ask', 'vision'):
                # Starting a different conversation abandons the suspended one.
                async with self.credentials:
                    if not self.access.valid(token):
                        return reply(401)
                    await self.discard_paused()
                    if not self.access.valid(token):
                        return reply(401)
            if dialogue is None:
                self.dialogue = dialogue = Dialogue(self.gateway_factory, generation)
            if op == 'vision':
                # Reuse only the local pagination buffer, including /action next.
                dialogue.forget_turn()
                dialogue.tail = text
                flag, response = dialogue.segment()
            else:
                try:
                    dialogue.idle, dialogue.wall_idle = self.access._deadline, self.access._wall_deadline
                    flag, response = await dialogue.turn(op, text, ticket)
                    if dialogue.ticket and flag != 'W':
                        # Capture the first page before synthesis or socket I/O.
                        # The firmware drops its ticket after hearing that page.
                        dialogue.first = flag, response
                except ValueError:
                    return reply(409)
                except Exception:
                    await dialogue.close()
                    flag, response = 'R', 'Hermes 连接中断，请在 Bridge 核对操作结果。'
            return await self.spoken_reply(token, flag, response, packed)


def make_app(access, gateway_factory=NativeClient):
    worker = Bridge(access, gateway_factory)
    app = web.Application(client_max_size=MAX_INPUT+1, handler_args={'auto_decompress': False})
    app.cleanup_ctx.append(worker.lifetime)
    app.router.add_route('*', '/{tail:.*}', worker.receive)
    return app


def start():
    os.umask(0o077)
    device_key()
    speak.warm()
    web.run_app(make_app(PinAccess(STATE)), host='127.0.0.1', port=PORT, print=None,
                access_log=None, keepalive_timeout=8, shutdown_timeout=6)
