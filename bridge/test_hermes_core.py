"""Exercise the real isolated worker protocol with a disposable offline agent."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import hermes_core as core


# This module is loaded only by the isolated child. Its second reply requires
# the first complete turn, so losing history cannot pass the protocol test.
_AGENT = """
class AIAgent:
    def __init__(self, **kwargs):
        self.__dict__.update(kwargs)
        assert self.enabled_toolsets == [] and self.max_iterations == 1
        assert self.skip_memory and not self.save_trajectories
        self.tools = self.valid_tool_names = self._fallback_chain = []
        self._session_db = self.session_db

    def run_conversation(self, *, user_message, system_message, conversation_history):
        if not conversation_history:
            reply = '42'
        else:
            assert [row['role'] for row in conversation_history] == ['user', 'assistant']
            reply = str(int(conversation_history[1]['content']) * 2)
        return dict(completed=True, failed=False, partial=False, interrupted=False,
                    model=self.model, base_url=self.base_url, provider=self.provider,
                    api_calls=1, final_response=reply, output_tokens=1)

    def close(self):
        pass
"""


class CoreTest(unittest.TestCase):
    def setUp(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, HOME=str(home)))
        app = home / ".hermes/hermes-agent"
        (app / "agent").mkdir(parents=True)
        (app / "agent/__init__.py").touch()
        (app / "hermes_bootstrap.py").touch()
        (app / "agent/safe_worker_policy.py").write_text(
            "def _bind_safe_worker_policy(*, safe_mode, ignore_user_config, config):\n"
            "    global safe\n"
            "    safe = safe_mode and ignore_user_config and not config['toolsets'] "
            "and not config['fallback_providers'] and not config['memory']['memory_enabled']\n"
            "def safe_worker_enabled(): return safe\n")
        (app / "hermes_constants.py").write_text(
            "import os, pathlib\ndef get_hermes_home(): return pathlib.Path(os.environ['HERMES_HOME'])\n")
        (app / "run_agent.py").write_text(_AGENT)
        install = hashlib.sha256(str(app).encode()).hexdigest()[:16]
        self.state = home / ".hermes/installs" / install
        env = self.state / "environments/fixture"
        (env / "bin").mkdir(parents=True)
        (env / "bin/python").symlink_to(sys.executable)
        (self.state / "facts.json").write_text(json.dumps(
            {"packages": {"venv": {"environment": str(env)}}}))
        key = home / ".omlx/agent-api-key"
        key.parent.mkdir(mode=0o700)
        key.write_text("offline-fixture-only")
        key.chmod(0o600)

    def test_runtime_rejects_outside_environment(self):
        (self.state / "facts.json").write_text(json.dumps(
            {"packages": {"venv": {"environment": str(Path.home())}}}))
        with self.assertRaisesRegex(RuntimeError, "Invalid Hermes environment"):
            core.HermesCore()

    def test_local_only(self):
        core._local_only("socket.connect", (None, ("127.0.0.1", 8000)))
        for event, args in (
            ("socket.connect", (None, ("127.0.0.1", 8001))),
            ("socket.getaddrinfo", ("example.invalid", 443)),
            ("socket.sendto", (None, ("192.0.2.1", 53))),
            ("socket.bind", ()), ("subprocess.Popen", ()), ("os.system", ()),
        ):
            with self.assertRaises(PermissionError):
                core._local_only(event, args)
        app, _ = core._runtime()
        guard = core._profile_guard(app)
        guard("open", (str(app / "run_agent.py"), "r", os.O_RDONLY))
        for path, flags in (
            (app / "run_agent.py", os.O_WRONLY),
            (app.parent / "config.yaml", os.O_RDONLY),
            (app.parent / ".env", os.O_RDONLY),
            (app.parent / "SOUL.md", os.O_RDONLY),
            (Path.home() / "Documents/private.txt", os.O_RDONLY),
        ):
            with self.assertRaises(PermissionError):
                guard("open", (str(path), None, flags))

    def test_bounds_and_filter(self):
        self.assertEqual(core._speech("<think>省略</think>**可以**"), "可以")
        self.assertLessEqual(len(core._speech("语音" * 140)), 80)
        self.assertRaises(ValueError, core._speech, "<think>private")
        c = core.HermesCore()
        for example in ("", "  ", "你" * 513, None):
            self.assertRaises(ValueError, c.ask, example)
        with patch.object(c, "_run", side_effect=lambda q: {"reply": "ok"}):
            for i in range(core.HISTORY_TURNS + 2):
                c.ask(str(i))
            self.assertEqual(len(c._history), core.HISTORY_TURNS * 2)
            c._last -= core.HISTORY_TTL + 1
            c.ask("new")
            self.assertEqual(len(c._history), 2)
            c.reset()
            self.assertFalse(c._history)

    def test_no_cloud_on_failure(self):
        c = core.HermesCore()
        with patch.object(core.subprocess, "run",
                          return_value=subprocess.CompletedProcess([], 1, b"")) as runner:
            self.assertRaises(RuntimeError, c.ask, "synthetic")
            self.assertEqual(runner.call_count, 1)
            args, kwargs = runner.call_args
            self.assertNotIn("synthetic", str(args))
            self.assertNotIn("OPENAI_API_KEY", kwargs["env"])
            self.assertNotEqual(kwargs["env"]["HERMES_HOME"], str(Path.home() / ".hermes"))
            self.assertFalse(c._history)

    def test_isolated_hermes_turns(self):
        c = core.HermesCore()
        for question, expected in (
            ("十五加二十七等于几？请只回复阿拉伯数字。", "42"),
            ("把上一题的答案乘二，只回答阿拉伯数字。", "84"),
        ):
            answer = c.ask(question)
            self.assertIn(expected, answer)
            self.assertLessEqual(len(answer), 80)
            self.assertEqual(c.last_check["engine"], "AIAgent")
            self.assertEqual(c.last_check["model"], core.MODEL)
            self.assertEqual(c.last_check["calls"], 1)
            self.assertEqual(c.last_check["fallbacks"], 0)
            self.assertEqual(c.last_check["tools"], 0)
        c.close()
        self.assertFalse(c._history)


if __name__ == "__main__":
    unittest.main(verbosity=2)
