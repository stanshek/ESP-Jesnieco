"""Isolated Mosaico conversations via the installed Hermes AIAgent and local oMLX.

One child per turn. Only the voice service retains recent text, in process memory.
Never load the desktop/gateway profile, its plugins, SOUL, history or credentials.
"""
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import time

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from model_config import BASE, LOCAL_TOKEN, MODELS, validate_model

MODEL = MODELS["vision"]
SYSTEM = (
    "你是 Jesnieco，在 Bridge 上运行的本地 Hermes 语音助手，用户通过随身小屏跟你说话。"
    "只根据本次对话和已有常识回答。默认说自然简短的中文，先给答案，最多 80 个字。"
    "内容要能直接朗读，不用 Markdown、表格、链接或表情。不输出密钥、推理过程或路径。"
    "你没有文件、网络、发送消息、控制主机或执行命令的工具，不能访问其他会话。"
    "不要声称执行了无法执行的操作。听不清时只追问一个关键点。"
)
HISTORY_TURNS = 4
HISTORY_TTL = 300
TURN_TIMEOUT = 38


def _runtime():
    """Resolve the PM-selected environment. Retain the venv shim, not its symlink target."""
    app = (Path.home() / ".hermes/hermes-agent").resolve(strict=True)
    install = hashlib.sha256(str(app).encode()).hexdigest()[:16]
    state = Path.home() / ".hermes/installs" / install
    facts = json.loads((state / "facts.json").read_text(encoding="utf-8"))
    venv = Path(facts["packages"]["venv"]["environment"]).resolve(strict=True)
    if not venv.is_relative_to((state / "environments").resolve(strict=True)):
        raise RuntimeError("Invalid Hermes environment")
    python = venv / "bin/python"
    if not python.is_file() or not (app / "run_agent.py").is_file():
        raise RuntimeError("Missing Hermes runtime")
    return app, python


def _speech(answer):
    answer = re.sub(r"<think>.*?</think>", "", answer, flags=re.S | re.I)
    answer = re.split(r"<think>|<tool_call>|<\|", answer, flags=re.I)[0]
    answer = " ".join(re.sub(r"[\x00-\x1f\x60*_#]+", " ", answer).split())
    if not answer:
        raise ValueError("No spoken answer")
    if len(answer) > 80:
        end = max(answer[:80].rfind(ch) for ch in "。！？.!?")
        answer = answer[:end + 1] if end >= 24 else answer[:79].rstrip() + "。"
    return answer


def _local_only(event, args):
    """Additional Python-level guard, installed only inside the disposable worker."""
    if event in {"socket.connect", "socket.sendto", "socket.getaddrinfo"}:
        addr = args[:2] if event == "socket.getaddrinfo" else args[1]
        if addr not in (("127.0.0.1", 8000), ("127.0.0.1", "8000")):
            raise PermissionError("Only local oMLX is available")
    elif event in {"subprocess.Popen", "os.system", "os.posix_spawn", "os.fork",
                   "os.exec", "os.spawn", "socket.gethostbyname", "socket.gethostbyaddr",
                   "socket.getnameinfo", "socket.bind", "socket.sendmsg"}:
        raise PermissionError("Not available to this voice worker")


def _profile_guard(app):
    """Keep ordinary Python file opens out of the user's home except runtime code.

    This guards against accidental profile access. It is not an OS sandbox.
    """
    root = str(app.parent.parent) + os.sep
    runtime = tuple(os.path.realpath(x) + os.sep for x in (app, sys.prefix, sys.base_prefix))
    scratch = str(Path.cwd()) + os.sep

    def check(event, args):
        if event != "open" or not isinstance(args[0], (str, bytes)):
            return
        path = os.path.abspath(os.fsdecode(args[0]))
        if not path.startswith(root):
            return
        path = os.path.realpath(path)
        if path.startswith(scratch):
            return
        if (not path.startswith(runtime)
                or args[2] & (os.O_CREAT | os.O_TRUNC | os.O_WRONLY | os.O_RDWR)):
            raise PermissionError("Private data is unavailable")

    return check


def _turn(app, payload):
    # The isolated child has a disposable HOME and cannot read the caller's config.
    model = validate_model(payload.pop("model"))
    sys.addaudithook(_local_only)
    sys.addaudithook(_profile_guard(app))
    sys.path.insert(0, str(app))
    logging.disable(100)
    import hermes_bootstrap  # noqa: F401  activate installed Hermes
    from agent.safe_worker_policy import _bind_safe_worker_policy, safe_worker_enabled

    # Frozen, process-local configuration before any plugin, agent or profile import.
    # The internal policy interface is version-dependent. Fail closed if unavailable.
    _bind_safe_worker_policy(
        safe_mode=True, ignore_user_config=True,
        config={
            "model": {"default": model, "provider": "custom", "base_url": BASE,
                      "context_length": 65536},
            "compression": {"enabled": False},
            "memory": {"memory_enabled": False, "user_profile_enabled": False},
            "skills": {"creation_nudge_interval": 0},
            "toolsets": [], "fallback_providers": [],
        },
    )
    from hermes_constants import get_hermes_home
    from run_agent import AIAgent

    if not safe_worker_enabled() or get_hermes_home().resolve() != Path.cwd() / ".hermes":
        raise RuntimeError("Unsafe agent profile")
    agent = AIAgent(
        api_key=payload.pop("auth"), base_url=BASE, provider="custom",
        model=model, api_mode="chat_completions", enabled_toolsets=[], max_iterations=1,
        save_trajectories=False, quiet_mode=True, skip_context_files=True,
        skip_memory=True, skip_background_review=True, side_agent=True,
        session_db=None, platform="mosaico", fallback_model={}, max_tokens=384,
        request_overrides={"extra_body": {"chat_template_kwargs": {"enable_thinking": False}}},
        reasoning_config={"enabled": False, "effort": "none"}, run_budget_seconds=30,
    )

    def verify():
        if (agent.model != model or agent.provider != "custom" or agent.tools
                or agent.valid_tool_names or agent._fallback_chain or agent._session_db is not None
                or not agent.skip_context_files or not agent.skip_background_review):
            raise RuntimeError("Unsafe agent settings")

    try:
        verify()
        result = agent.run_conversation(
            user_message=payload["question"], system_message=SYSTEM,
            conversation_history=payload["history"],
        )
        verify()
        if (not result["completed"] or result["failed"] or result["partial"]
                or result["interrupted"] or result["model"] != model
                or result["base_url"].rstrip("/") != BASE or result["provider"] != "custom"
                or result.get("served_model") not in (None, "", model)
                or result["api_calls"] != 1):
            raise RuntimeError("No complete local response")
        return {"reply": _speech(result["final_response"]), "model": result["model"],
                "engine": type(agent).__name__, "tools": len(agent.valid_tool_names),
                "fallbacks": len(agent._fallback_chain), "calls": result["api_calls"],
                "tokens": result["output_tokens"]}
    finally:
        agent.close()


def _worker():
    # Isolate SDK banners, native diagnostics and tracebacks from the protocol.
    out = os.dup(1)
    with open(os.devnull, "wb") as null:
        os.dup2(null.fileno(), 1)
        os.dup2(null.fileno(), 2)
    try:
        result = _turn(Path(sys.argv[2]), json.load(sys.stdin))
        os.write(out, json.dumps(result, ensure_ascii=False).encode("utf-8"))
        return 0
    except Exception:
        return 1
    finally:
        os.close(out)


class HermesCore:
    """One synchronous device conversation. Do not share across devices."""
    def __init__(self):
        self._lock = threading.Lock()
        self._history = []
        self._last = 0.0
        self.last_check = {}
        _runtime()

    def reset(self):
        with self._lock:
            self._history.clear()
            self.last_check.clear()
            self._last = 0.0

    close = reset

    def ask(self, text: str) -> str:
        if not isinstance(text, str) or not (0 < len(text.strip()) <= 512):
            raise ValueError("Invalid voice input")
        with self._lock:
            self.last_check.clear()
            if time.monotonic() - self._last > HISTORY_TTL:
                self._history.clear()
            result = self._run(text.strip())
            reply = result.pop("reply")
            self._history.extend(({"role": "user", "content": text.strip()},
                                  {"role": "assistant", "content": reply}))
            self._history = self._history[-2 * HISTORY_TURNS:]
            self._last = time.monotonic()
            self.last_check = result
            return reply

    def _run(self, question):
        app, python = _runtime()
        key = LOCAL_TOKEN.read_text()
        data = json.dumps({"question": question, "history": self._history,
                           "auth": key, "model": MODEL}).encode("utf-8")
        with tempfile.TemporaryDirectory(prefix="mosaico-hermes-") as home:
            profile = Path(home) / ".hermes"
            profile.mkdir(mode=0o700)
            env = {"HOME": home, "TMPDIR": home, "HERMES_HOME": str(profile),
                   "HERMES_INSTALL_STATE_DIR": str(Path(home) / "runtime"),
                   "HERMES_RUNTIME_DIR": str(app.parent / "tools"),
                   "HERMES_DISABLE_LAZY_INSTALLS": "1", "NO_PROXY": "*",
                   "PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LANG": "en_US.UTF-8"}
            try:
                proc = subprocess.run(
                    [str(python), "-I", "-B", str(Path(__file__).resolve()), "--worker", str(app)],
                    cwd=home, env=env, input=data, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                    timeout=TURN_TIMEOUT, check=False,
                )
            except subprocess.TimeoutExpired:
                raise TimeoutError("Local Hermes timed out") from None
            if proc.returncode or not proc.stdout or key.encode() in proc.stdout:
                raise RuntimeError("Local Hermes unavailable")
            return json.loads(proc.stdout)


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] != "--worker":
        raise SystemExit("Import HermesCore from the voice server.")
    raise SystemExit(_worker())
