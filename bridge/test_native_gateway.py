"""Offline protocol tests for the native, single-unlock Hermes gateway client."""
import asyncio
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import native_gateway as native


class FakeGateway:
    def __init__(self):
        self.calls = []
        self.events = asyncio.Queue()
        self.turn = 0
        self.stale = False
        self.submitted = asyncio.Event()

    async def rpc(self, method, **params):
        self.calls.append((method, params))
        if method == "session.create":
            return {"stored_session_id": "fresh", "messages": [], "pending": []}
        if method == "prompt.submit":
            self.turn += 1
            self.submitted.set()
            return {"admission_id": str(self.turn), "status": "queued"}
        if method in ("approval.respond", "clarify.respond"):
            return {"status": "already_resolved" if self.stale else "resolved",
                    "prompt_id": params["prompt_id"]}
        if method == "prompt.cancel":
            return {}
        raise AssertionError(method)

    def event(self, kind, payload, sid="fresh", turn=None):
        self.events.put_nowait({"method": "event", "params": {
            "type": kind, "session_id": sid, "admission_id": str(turn or self.turn),
            "execution_generation": 42, "payload": payload}})

    def done(self, text, **kw):
        self.event("message.complete", {"outcome": "completed", "status": "complete", "text": text}, **kw)

    def control(self, kind="approval", **kw):
        payload = {"kind": kind, "prompt_id": "p", "execution_generation": 42,
                   "choices": ["once", "deny", "session", "always"], "command": "echo demo"}
        self.event(kind + ".request", {**payload, **kw})


class NativeGatewayTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.client = FakeGateway()
        self.chat = native.Conversation(self.client)

    async def ask(self, text="六乘七"):
        self.assertIsNone(await self.chat.begin({"op": "ask", "text": text}))

    async def receive(self):
        return await asyncio.wait_for(self.chat.receive(), 0.5)

    async def test_isolated_native_session_and_context(self):
        await self.ask()
        self.client.done("其他会话", sid="elsewhere")
        self.client.done("其他问题", turn=99)
        self.client.event("message.delta", {"text": "不会播报"})
        self.client.done("42")
        self.assertEqual(await self.receive(), {"kind": "answer", "text": "42"})
        await self.ask("再乘二")
        self.client.done("上一轮重复回包", turn=1)
        self.client.done("84")
        self.assertEqual((await self.receive())["text"], "84")
        create, first, second = self.client.calls
        self.assertEqual(create[0], "session.create")
        self.assertEqual(set(create[1]), {"source", "cwd", "request_id"})
        self.assertEqual(create[1]["source"], "cli")
        self.assertEqual(create[1]["cwd"], str(Path.home()))
        self.assertNotEqual(first[1]["input_id"], second[1]["input_id"])
        for method, params in (first, second):
            self.assertEqual(method, "prompt.submit")
            self.assertEqual(params["session_id"], "fresh")
            self.assertEqual(set(params), {"session_id", "input_id", "text"})

    async def test_native_choice_only_and_full_edit(self):
        self.assertEqual((await self.chat.begin({"op": "allow"}))["kind"], "error")
        self.assertEqual(self.client.calls, [])
        await self.ask()
        cmd = "echo " + "甲" * 10000 + " END"
        self.client.control(command=cmd, description="请求", edit={"diff": "尾部"})
        result = await self.receive()
        self.assertEqual(result["kind"], "approval")
        self.assertIn(cmd, result["text"])
        self.assertIn("尾部", result["text"])
        self.assertEqual((await self.chat.begin({"op": "ask", "text": "同意"}))["kind"], "error")
        self.assertEqual(len(self.client.calls), 2)
        await self.chat.begin({"op": "allow", "choice": "always"})
        self.assertEqual(self.client.calls[-1], ("approval.respond", {
            "session_id": "fresh", "prompt_id": "p", "execution_generation": 42, "choice": "once"}))
        self.client.event("approval.settled", {"prompt_id": "p"})
        self.client.control(prompt_id="p2")
        self.assertEqual((await self.receive())["kind"], "approval")
        await self.chat.begin({"op": "deny"})
        self.assertEqual(self.client.calls[-1][1]["choice"], "deny")
        self.assertEqual(self.client.calls[-1][1]["prompt_id"], "p2")

    async def test_ask_answers_clarification(self):
        await self.ask()
        self.client.control(kind="clarify", question="选哪个？", choices=["甲", "乙"])
        self.assertEqual(await self.receive(), {"kind": "clarify", "text": "选哪个？\n甲、乙"})
        self.assertEqual((await self.chat.begin({"op": "allow"}))["kind"], "error")
        await self.ask("乙")
        self.assertEqual(self.client.calls[-1], ("clarify.respond", {
            "session_id": "fresh", "prompt_id": "p", "execution_generation": 42, "answer": "乙"}))
        self.assertEqual(self.client.turn, 1)

    async def test_stale_or_missing_control_never_transfers(self):
        await self.ask()
        self.client.control()
        await self.receive()
        self.client.stale = True
        with self.assertRaises(native.LostTurn):
            await self.chat.begin({"op": "allow"})
        await self.chat.cancel()
        self.assertEqual(self.client.calls[-1], ("prompt.cancel", {"session_id": "fresh", "admission_id": "1"}))

    async def test_gateway_errors_are_not_spoken_or_retried(self):
        await self.ask()
        self.client.event("message.complete", {"outcome": "failed", "status": "error", "text": "private"})
        result = await self.receive()
        self.assertEqual(result["kind"], "error")
        self.assertNotIn("private", result["text"])
        self.assertEqual(self.client.turn, 1)
        await self.ask()
        self.client.events.put_nowait(ConnectionError("private"))
        with self.assertRaises(native.LostTurn):
            await self.receive()
        self.assertEqual(self.client.turn, 2)

    async def test_unreadable_or_mismatched_controls_and_replay_gap(self):
        await self.ask()
        for kw in ({"command": ""}, {"execution_generation": 1}, {"choices": ["always", "deny"]}):
            self.client.control(**kw)
            with self.assertRaises(native.LostTurn):
                await self.receive()
        self.client.event("session.replay_gap", {})
        with self.assertRaises(native.LostTurn):
            await self.receive()
        self.assertEqual(len(self.client.calls), 2)

    async def test_no_voice_collection_of_secrets(self):
        await self.ask()
        for method in ("sudo", "secret", "vault.unlock_prompt", "vault.code", "vault.save_login"):
            self.client.events.put_nowait({"method": method, "params": {"session_id": "fresh"}})
            with self.assertRaises(native.NeedsDesktop):
                await self.receive()
        self.assertEqual(len(self.client.calls), 2)

    async def test_early_lock_does_not_start_a_turn(self):
        reader = asyncio.StreamReader()
        reader.feed_data(b'{"op":"ask","text":"test"}\n{"op":"close"}\n')
        await native.serve(self.client, reader)
        self.assertEqual(self.client.calls, [])

    async def test_input_lock_cancels_running_turn_without_approval(self):
        for exit_input in (None, {"op": "close"}, {"op": "allow"}):
            reader = asyncio.StreamReader()
            client = FakeGateway()
            with patch.object(native, "emit") as emit:
                run = asyncio.create_task(native.serve(client, reader))
                reader.feed_data(b'{"op":"ask","text":"test"}\n')
                await asyncio.wait_for(client.submitted.wait(), 0.5)
                if exit_input:
                    reader.feed_data((json.dumps(exit_input) + "\n").encode())
                else:
                    reader.feed_eof()
                await asyncio.wait_for(run, 0.5)
                emit.assert_not_called()
            self.assertEqual([m for m, _ in client.calls], ["session.create", "prompt.submit", "prompt.cancel"])


if __name__ == "__main__":
    unittest.main()
