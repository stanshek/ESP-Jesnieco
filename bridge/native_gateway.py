"""One unlocked device conversation, attached to Bridge's existing Hermes owner.

Only the owner loads the profile, builds the agent, executes tools and decides
when to ask for approval. Never reconnect or resubmit after an uncertain result.
"""
import asyncio
import contextlib
import json
import os
from pathlib import Path
import signal
import sys
import uuid


class LostTurn(Exception):
    """The gateway no longer has an unambiguous answer for this request."""


class NeedsDesktop(Exception):
    """Never collect passwords or other desktop-only values by voice."""


def error(text):
    return {"kind": "error", "text": text}


@contextlib.asynccontextmanager
async def gateway():
    home = Path.home() / ".hermes"
    os.environ["HERMES_HOME"] = str(home)
    sys.path.insert(0, str(home / "hermes-agent"))
    from hermes_cli.gateway_client import connect_gateway
    from hermes_cli.gateway_runtime import discover_gateway_endpoint

    # Discovery checks control-socket ownership and the loopback origin.
    # Passing an explicit endpoint prevents auto-start and remote URL fallback.
    found = await asyncio.to_thread(discover_gateway_endpoint, home)
    if found.state != "ready" or found.endpoint is None:
        raise LostTurn()
    async with connect_gateway(endpoint=found.endpoint) as client:
        yield client


def present(prompt):
    """Display exactly the gateway's redacted command and any edit proposal."""
    kind = prompt["kind"]
    choices = prompt.get("choices") or []
    if kind == "approval":
        command = prompt.get("command") or ""
        if not command.strip() and not prompt.get("edit"):
            raise LostTurn()
        if "once" not in choices or "deny" not in choices:
            raise LostTurn()
        parts = [prompt.get("description"), command]
        if "edit" in prompt:
            parts.append(json.dumps(prompt["edit"], ensure_ascii=False, separators=(",", ":")))
    else:
        if not prompt.get("question"):
            raise LostTurn()
        parts = [prompt["question"], "、".join(choices)]
    return {"kind": kind, "text": "\n".join(part for part in parts if part)}


class Conversation:
    def __init__(self, client):
        self.client = client
        self.sid = self.admission = self.prompt = None

    async def begin(self, command, *, closed=None):
        """Submit or answer one native control. A control never starts a new turn."""
        if not isinstance(command, dict):
            return error("请求格式有误。")
        op, text = command.get("op"), command.get("text")
        if op == "ask" and (not isinstance(text, str) or not text.strip()):
            return error("没有听清，请再说一次。")
        if self.prompt is not None:
            p = self.prompt
            if p["kind"] == "approval":
                if op not in ("allow", "deny"):
                    return error("请先在设备上确认或拒绝这次操作。")
                response = {"choice": "once" if op == "allow" else "deny"}
            else:
                if op != "ask":
                    return error("请回答 Hermes 的问题。")
                response = {"answer": text}
            result = await self.client.rpc(
                p["kind"] + ".respond", session_id=self.sid, prompt_id=p["prompt_id"],
                execution_generation=p["execution_generation"], **response)
            if result.get("status") != "resolved" or result.get("prompt_id") != p["prompt_id"]:
                raise LostTurn()
            self.prompt = None
            return None
        if op != "ask" or self.admission is not None:
            return error("没有等待确认的操作。")
        if self.sid is None:
            # A fresh native CLI conversation per unlock, never another viewer's
            # latest session. No launch flags, tool selection or route overrides.
            snap = await self.client.rpc("session.create", request_id=uuid.uuid4().hex,
                                         source="cli", cwd=str(Path.home()))
            self.sid = snap["stored_session_id"]
            if not self.sid or snap.get("messages") or snap.get("pending") or snap.get("prompts"):
                raise LostTurn()
        if closed and closed():
            raise asyncio.CancelledError()
        receipt = await self.client.rpc("prompt.submit", session_id=self.sid,
                                        input_id=uuid.uuid4().hex, text=text)
        if receipt.get("status") not in ("queued", "started") or not receipt.get("admission_id"):
            raise LostTurn()
        self.admission = receipt["admission_id"]
        return None

    async def receive(self):
        while True:
            frame = await self.client.events.get()
            if isinstance(frame, BaseException):
                raise LostTurn()
            e = frame.get("params", {})
            if e.get("session_id") != self.sid:
                continue
            if frame.get("method") in ("sudo", "secret", "vault.unlock_prompt", "vault.code", "vault.save_login"):
                raise NeedsDesktop()
            if frame.get("method") != "event":
                continue
            kind, p = e.get("type"), e.get("payload") or {}
            if kind == "session.replay_gap":
                raise LostTurn()
            if (e.get("admission_id") or p.get("admission_id")) != self.admission:
                continue
            if kind in ("approval.request", "clarify.request"):
                if (p.get("kind") != kind.split(".")[0] or not p.get("prompt_id")
                        or type(p.get("execution_generation")) is not int
                        or p["execution_generation"] != e.get("execution_generation", p["execution_generation"])):
                    raise LostTurn()
                result = present(p)
                self.prompt = p
                return result
            if kind == "message.complete":
                self.admission = None
                text = p.get("text") or p.get("content")
                if (p.get("outcome") != "completed" or p.get("status") != "complete"
                        or not isinstance(text, str) or not text.strip()):
                    return error("Hermes 没有完成本次回答，请在电脑上核对。")
                return {"kind": "answer", "text": text}

    async def cancel(self):
        # Disconnect alone detaches a viewer and leaves its work running.
        # Cancel only our admission. Already-executed effects cannot be undone.
        if self.admission:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self.client.rpc(
                    "prompt.cancel", session_id=self.sid, admission_id=self.admission), 1.5)


def emit(result):
    print(json.dumps(result, ensure_ascii=False), flush=True)


async def serve(client, reader):
    """One request per reply. Also observe a lock/EOF during a long turn."""
    conversation = Conversation(client)
    line = asyncio.create_task(reader.readline())
    reply = None
    try:
        while True:
            raw = await line
            if not raw:
                return
            command = json.loads(raw)
            if command == {"op": "close"}:
                return
            line = asyncio.create_task(reader.readline())
            # Consume any already buffered lock/EOF before dispatching.
            await asyncio.sleep(0)
            if line.done():
                return
            result = await conversation.begin(command, closed=line.done)
            if result is None:
                reply = asyncio.create_task(conversation.receive())
                await asyncio.wait((line, reply), return_when=asyncio.FIRST_COMPLETED)
                if line.done():
                    # Close, EOF or out-of-order input: never pre-authorize a prompt.
                    return
                result = reply.result()
            emit(result)
    finally:
        for task in (line, reply):
            if task is not None:
                task.cancel()
        await asyncio.gather(*(task for task in (line, reply) if task is not None), return_exceptions=True)
        await conversation.cancel()


async def main():
    loop = asyncio.get_running_loop()
    reader = asyncio.StreamReader()
    transport, _ = await loop.connect_read_pipe(lambda: asyncio.StreamReaderProtocol(reader), sys.stdin.buffer)
    loop.add_signal_handler(signal.SIGTERM, reader.feed_eof)
    try:
        async with gateway() as client:
            await serve(client, reader)
    finally:
        transport.close()
        loop.remove_signal_handler(signal.SIGTERM)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except asyncio.CancelledError:
        pass
    except NeedsDesktop:
        emit(error("这一步需要在电脑上处理。请勿对设备说出密码或密钥。"))
    except Exception:
        # Never put gateway traces, tool output, tickets or history on the wire.
        emit(error("Hermes 连接或会话已失效。操作可能已执行，请先在电脑上核对。"))
