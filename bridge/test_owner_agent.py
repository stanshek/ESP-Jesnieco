"""Offline gate and Hermes integration checks using only an isolated test profile."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from owner_agent import _DISPATCH_FILES, _Gate, _verify, _voice_tools, _document_number, build_agent


def _fixture_dispatch(app):
    """Pin only the test files we just created, never an installed checkout."""
    pins = {}
    for path in _DISPATCH_FILES:
        file = app / path
        file.parent.mkdir(parents=True, exist_ok=True)
        body = f"# Synthetic fixture {path}\n".encode()
        with file.open("xb") as stream:
            stream.write(body)
        pins[path] = hashlib.sha256(body).hexdigest()
    return pins


class GateTests(unittest.TestCase):
    def test_document_search_does_not_request_whole_file(self):
        for question in ("搜 PDF 正文里的交付日期", "查一下Word文件里的地点", "在Word里查发货日期", "在扫描件中找总额",
                         "在整份扫描版 PDF 里逐页搜索付款期限", "搜索 PDF 全文"):
            self.assertIn("search_files", _voice_tools(question))
            self.assertEqual(_voice_tools(question), {"search_files"})
        for question in ("读取这份PDF", "搜 Word 并打开全文", "查一下文稿的笔记", "查 PDF 然后保存", "联网搜索 PDF"):
            self.assertIn("read_file", _voice_tools(question))

    def test_numeric_lookup_uses_unique_document_hit_not_nearby_numbers(self):
        question = "在 PDF 里搜索取货编号，只说后面的数字"
        row = {"content": "取货编号：0057", "path": "/example.pdf", "matched": True}
        other = dict(row, content="其他编号 2345", matched=False)

        def lookup(q=question, rows=(row, other), offset=0, **flags):
            return _document_number(q, {"pattern": "取货编号", "offset": offset},
                                    json.dumps(dict(matches=rows, **flags)))
        self.assertEqual(lookup(), "0057")
        self.assertEqual(lookup(rows=[dict(row, path="/demo.docx")]), "0057")
        self.assertIsNone(lookup(rows=[row, row]))
        self.assertIsNone(lookup(rows=[dict(row, content="取货编号：0057 其他编号 2345")]))
        self.assertIsNone(lookup(rows=[dict(row, path="/demo.txt")]))
        self.assertIsNone(lookup(truncated=True))
        self.assertIsNone(lookup(offset=1))
        self.assertIsNone(lookup("搜取货编号，只说最后两位数字"))
        self.assertIsNone(lookup("搜取货编号，只说后面的六位数字"))
        self.assertEqual(lookup("搜取货编号，只说后面的四位数字"), "0057")
        self.assertIsNone(lookup("帮我搜一下 PDF，取货编号在哪一页"))
        self.assertIsNone(lookup("查其他数字，只说后面的编号"))

    def test_exact_single_use(self):
        def consent(name, args):
            self.assertEqual((name, args), ("read_file", {"path": "/tmp/probe"}))
            args["path"] = "/tmp/changed"
            return True
        gate = _Gate(consent)

        def execute(args):
            self.assertEqual(args, {"path": "/tmp/probe"})
            gate.registry("read_file", args)
            return "ok"

        self.assertEqual(gate.call("read_file", {"path": "/tmp/probe"}, execute), "ok")
        with self.assertRaises(PermissionError):
            gate.registry("read_file", {"path": "/tmp/probe"})

    def test_denial_or_callback_error_halts_turn(self):
        for result in (False, None, "yes", 1, TimeoutError()):
            callback = Mock(side_effect=[result, True])
            gate = _Gate(callback)
            gate.agent = Mock()
            action = Mock()
            for name in ("memory", "read_file"):
                with self.assertRaises(PermissionError):
                    gate.call(name, {}, action)
            action.assert_not_called()
            self.assertEqual(callback.call_count, 1)
            gate.agent.interrupt.assert_called_once_with(hard_cancel=True)

    def test_denied_concurrent_batch_cannot_resume(self):
        callback = Mock(return_value=False)
        gate = _Gate(callback)
        action = Mock()
        with ThreadPoolExecutor(max_workers=4) as workers:
            tasks = [workers.submit(gate.call, "read_file", {}, action) for _ in range(8)]
            for task in tasks:
                with self.assertRaises(PermissionError):
                    task.result(timeout=2)
        action.assert_not_called()
        callback.assert_called_once()

    def test_mismatched_permit_or_handler_error_stops_turn(self):
        for failed in (
            lambda args: gate.registry("read_file", {"path": "/changed"}),
            lambda args: gate.registry("write_file", args),
            lambda args: gate.call("terminal", {}, lambda _: "nested"),
            lambda args: 1 / 0,
        ):
            gate = _Gate(lambda *_: True)
            with self.assertRaises(PermissionError):
                gate.call("read_file", {"path": "/test"}, failed)
            self.assertTrue(gate.denied.is_set())

    def test_no_wrappers_routes_or_background(self):
        for name, args in [
            ("tool_call", {}), ("delegate_task", {}), ("execute_code", {}),
            ("process_manage", {}), ("skill_manage", {}), ("cronjob_manage", {}),
            ("session_search", {"profile": "other"}), ("session_search", {"session_id": "p/id"}),
            ("read_file", {"device": "user"}), ("terminal", {"background": True}),
            ("terminal", {"command": "printf 1 &"}), ("read_file", {"limit": float("nan")}),
        ]:
            callback = Mock(return_value=True)
            action = Mock()
            with self.assertRaises(PermissionError):
                _Gate(callback).call(name, args, action)
            callback.assert_not_called()
            action.assert_not_called()

    def test_web_scope_is_transient(self):
        gate = _Gate(lambda *_: True)
        gate.audit("socket.connect", (None, ("127.0.0.1", 8000)))

        def check():
            gate.audit("socket.getaddrinfo", ("api.tavily.com", 443))
            gate.audit("socket.getaddrinfo", ("example.invalid", 443))
            with self.assertRaises(PermissionError):
                gate.audit("socket.getaddrinfo", ("other.invalid", 443))
            with self.assertRaises(PermissionError):
                gate.audit("socket.connect", (None, ("192.0.2.1", 443)))

        gate.call("web_extract", {"urls": ["https://example.invalid/test"]}, lambda _: check())
        with self.assertRaises(PermissionError):
            gate.audit("socket.getaddrinfo", ("api.tavily.com", 443))

    def test_only_current_provider_hits_are_evidence(self):
        approve=Mock(return_value=True)
        gate=_Gate(approve)
        page='https://example.com/news'
        unrelated='https://example.com/other'
        args={'urls':[page]}
        result={'success':True,'data':{'web':[{'url':page,'description':unrelated}]}}
        gate.record_search({'success':False,'data':result['data']})
        gate.record_search('unparseable')
        self.assertFalse(gate.result_urls)
        gate.record_search(json.dumps(result))
        gate.call('web_extract',args,lambda _:None)
        approve.assert_called_with('web_extract',args,[page])
        gate.call('web_extract',{'urls':[unrelated]},lambda _:None)
        approve.assert_called_with('web_extract',{'urls':[unrelated]})
        other=_Gate(approve)
        other.call('web_extract',args,lambda _:None)
        approve.assert_called_with('web_extract',args)

    def test_legacy_worker_refuses_unreviewed_dispatch_before_imports(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, HOME=str(home)))
        app = home / ".hermes/hermes-agent"
        pins = _fixture_dispatch(app)
        gate = Mock()
        # Even a complete matching file layout is untrusted in a public build.
        self.assertTrue(pins)
        self.assertFalse(any(_DISPATCH_FILES.values()))
        with self.assertRaisesRegex(RuntimeError, "Hermes dispatch has changed"):
            build_agent(app, "offline", gate)
        with patch.dict(_DISPATCH_FILES, pins):
            (app / "run_agent.py").write_text("# changed after verification")
            with self.assertRaisesRegex(RuntimeError, "Hermes dispatch has changed"):
                build_agent(app, "offline", gate)
        gate.install_network_guard.assert_not_called()
        gate.install.assert_not_called()

    def test_disposable_hermes_worker(self):
        # Gate.install patches the process-wide tool registry and audit hook.
        with tempfile.TemporaryDirectory(prefix="mosaico-owner-test-") as folder:
            root = Path(folder).resolve()
            env = {"HOME": str(root), "TMPDIR": str(root), "PATH": "/usr/bin:/bin",
                   "LANG": "en_US.UTF-8"}
            subprocess.run([sys.executable, "-B", "-I", str(Path(__file__).resolve()),
                            "--mock-turn"], cwd=root, env=env, timeout=35, check=True)


def _mock_runtime(profile):
    """Stand in for Hermes' API surface. The real gate wraps all three dispatch layers."""
    class Registry:
        def __init__(self):
            self.handlers = {
                "read_file": lambda a: Path(a["path"]).read_text(),
                "write_file": lambda a: Path(a["path"]).write_text(a["content"]),
                "terminal": lambda a: {"printf 90421": "90421"}[a["command"]],
                "session_search": lambda a: json.dumps({"matches": []}),
            }

        def get_entry(self, name):
            return self.handlers.get(name)

        def register(self, name, handler, **kwargs):
            self.handlers[name] = handler

        def dispatch(self, name, args):
            return self.handlers[name](args)

        def get_definitions(self, names, **kwargs):
            return [{"function": {"name": name, "parameters": {"properties": {
                    "path": {}, "pattern": {}}}}} for name in names]

    registry = Registry()
    executor = SimpleNamespace(_dispatch_authorized_once=lambda agent, state, ref, execute:
                               execute(json.loads(ref.arguments)))
    config = {}

    class AIAgent:
        def __init__(self, **kwargs):
            self.__dict__.update(kwargs)
            self._session_db = self.session_db
            self.persistence = self._memory_manager = None
            self._memory_store = config["memory"]["memory_enabled"]
            self.compression_enabled = config["compression"]["enabled"]
            self._fallback_chain = config["fallback_providers"]
            self.tools = registry.get_definitions([*registry.handlers, "search_files", "delegate_task"])

        def _execute_tool_calls(self, message, rows, *args, **kwargs):
            for call in message.tool_calls:
                ref = call.function
                result = executor._dispatch_authorized_once(
                    self, None, ref, execute=lambda params: registry.dispatch(ref.name, params))
                rows.append({"content": result})

        def close(self):
            pass

    # The process is disposable and has no real Hermes dependencies or profile.
    sys.modules.update({
        "hermes_bootstrap": SimpleNamespace(),
        "hermes_constants": SimpleNamespace(get_hermes_home=lambda: profile),
        "run_agent": SimpleNamespace(AIAgent=AIAgent),
        "agent": SimpleNamespace(tool_executor=executor,
                                 tool_dispatch_helpers=SimpleNamespace(_NEVER_PARALLEL_TOOLS=set())),
        "agent.safe_worker_policy": SimpleNamespace(_bind_worker_config=config.update,
                                                     safe_worker_enabled=lambda: False),
        "approval.gate": SimpleNamespace(is_approval_bypass_active=lambda: False),
        "tools": SimpleNamespace(terminal_tool=SimpleNamespace(), web_tools_truncate=SimpleNamespace()),
        "tools.registry": SimpleNamespace(ToolRegistry=Registry, registry=registry),
        "tools.arg_coercion": SimpleNamespace(coerce_tool_args=lambda name, args: args),
        "tools.mcp": SimpleNamespace(transport=SimpleNamespace()),
        "tools.context": SimpleNamespace(host_feature_enabled=lambda name: name == "session_recall"),
        "yaml": SimpleNamespace(safe_load=json.loads),
        "dotenv": SimpleNamespace(dotenv_values=lambda p, **kw: dict(
            line.split("=", 1) for line in p.read_text().splitlines())),
    })


def _mock_turn():
    profile = Path.home() / ".hermes"
    profile.mkdir(mode=0o700)
    app = profile / "hermes-agent"
    pins = _fixture_dispatch(app)
    (profile / "config.yaml").write_text(json.dumps({"memory": {
        "memory_enabled": True, "user_profile_enabled": True}}))
    (profile / ".env").write_text(f"HERMES_WRITE_SAFE_ROOT={Path.home()}\n")
    _mock_runtime(profile)
    probe = Path.home() / "probe.txt"
    probe.write_text("25937")
    decisions = []
    docs = Path.home() / "Documents"
    docs.mkdir()
    (docs / "example.md").write_text("keyword 51728")
    search_args = {"target":"content","pattern":"keyword","path":str(docs)}
    written = Path.home() / "confirmed-write.txt"
    write_args = {"path": str(written), "content": "isolated-write-74421"}

    def authorize(name, args):
        decisions.append(name)
        return ((name, args) in (("read_file", {"path": str(probe)}),
                                 ("write_file", write_args),
                                 ("system_status", {"topic":"disk"}),
                                 ("search_files", search_args),
                                 ("terminal", {"command":"uname -s"}),
                                 ("terminal", {"command": "printf 90421"}),
                                 ("session_search", {"query": "synthetic-test-marker"})))

    gate = _Gate(authorize)
    with patch.dict(_DISPATCH_FILES, pins):
        agent = build_agent(app, "unused-in-offline-test", gate)

    def batch(*calls):
        rows = []
        tools = [SimpleNamespace(id=f"call_{i}", type="function",
                     function=SimpleNamespace(name=n, arguments=json.dumps(a)))
                 for i, (n, a) in enumerate(calls)]
        agent._execute_tool_calls(SimpleNamespace(tool_calls=tools), rows, "probe", api_call_count=1)
        return rows

    try:
        _verify(agent, gate)
        assert agent.load_soul_identity and agent.skip_memory
        assert "delegate_task" not in agent.valid_tool_names
        assert os.environ["HERMES_WRITE_SAFE_ROOT"] == str(Path.home())
        assert "system_status" in agent.valid_tool_names
        with patch("system_status._snapshot", return_value={"free_GiB": 16}) as snapshot:
            assert "free_GiB" in str(batch(("system_status", {"topic": "disk"})))
            snapshot.assert_called_once_with("disk")
        search_rows = batch(("search_files", search_args))
        assert "51728" in str(search_rows), (search_rows, decisions)
        with patch("system_status._run", return_value="FixtureOS") as fixed:
            assert "FixtureOS" in str(batch(("terminal", {"command": "uname -s"})))
            fixed.assert_called_once_with(("/usr/bin/uname", "-s"))
        assert "90421" in str(batch(("terminal", {"command": "printf 90421"})))
        read = ("read_file", {"path": str(probe)})
        assert "25937" in str(batch(read))
        assert not written.exists()
        batch(("write_file", write_args))
        assert written.read_text().strip() == write_args["content"]
        assert agent._get_session_db_for_recall().db_path == profile
        rows = batch(("session_search", {"query": "synthetic-test-marker"}))
        assert rows and '"error"' not in rows[0]["content"]
        _verify(agent, gate)
        decisions.clear()
        try:
            batch(("read_file", {"path": str(Path.home() / "refused.txt")}), read)
        except PermissionError:
            pass
        else:
            raise AssertionError("denied batch did not stop")
        assert gate.denied.is_set() and decisions == ["read_file"]
    finally:
        agent.close()


if __name__ == "__main__":
    if sys.argv[1:] == ["--mock-turn"]:
        with tempfile.TemporaryDirectory() as home, patch.dict(os.environ, HOME=str(Path(home).resolve())):
            _mock_turn()
    else:
        unittest.main(verbosity=2)
