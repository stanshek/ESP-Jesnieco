"""Synthetic profiles only. Set JESNIECO_TEST_HERMES_INDEX=real to use installed index code."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from skill_reader import is_skill_request, read_skill


class SkillReaderTests(unittest.TestCase):
    def test_valid_shapes(self):
        self.assertTrue(is_skill_request({"name": "category/voice-example"}))
        for item in ("references/用法.md", "scripts/demo.py", "templates/sample/settings.yaml"):
            self.assertTrue(is_skill_request({"name": "voice-example", "file_path": item}))

    def test_invalid_shapes(self):
        for args in (None, {}, {"name": "../outside"}, {"name": "/root"},
                     {"name": "opaque:plugin"}, {"name": "x", "unknown": 1},
                     {"name": "x", "file_path": None}, {"name": ["x"]}):
            self.assertFalse(is_skill_request(args))
        for path in ("../other/SKILL.md", "/tmp/readme.md", "references/../other.md",
                     "references//text.md", "references/./text.md", "references/credentials.json",
                     "scripts/secret-token.txt", "references/.env", "scripts/id_rsa.txt",
                     "assets/image.png", "assets/foo.key", "references/a\\b.txt",
                     "templates/passwords.txt", "assets/a\x00.md", "references/.hide/text.md"):
            with self.subTest(path=path):
                self.assertFalse(is_skill_request({"name": "demo", "file_path": path}))

    def test_real_index_disposable_profile(self):
        app, python = None, sys.executable
        if os.environ.get("JESNIECO_TEST_HERMES_INDEX") == "real":
            from hermes_core import _runtime
            app, python = _runtime()
        with tempfile.TemporaryDirectory(prefix="mosaico-skill-") as folder:
            root = Path(folder).resolve()
            profile = root / ".hermes"
            profile.mkdir(mode=0o700)
            env = {"HOME": str(root), "TMPDIR": str(root), "HERMES_HOME": str(profile),
                   "HERMES_INSTALL_STATE_DIR": str(root / "runtime"),
                   "HERMES_RUNTIME_DIR": str((app.parent if app else root) / "tools"),
                   "HERMES_DISABLE_LAZY_INSTALLS": "1",
                   "PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LANG": "en_US.UTF-8"}
            subprocess.run([str(python), "-I", "-B", str(Path(__file__).resolve()),
                            "--synthetic", *([str(app)] if app else [])], cwd=root, env=env, timeout=30, check=True)


def _fixture_index(profile):
    """Model just the Hermes v5 snapshot and prompt cache in the isolated child."""
    skills = profile / "skills"
    manifest, entries, advertised = {}, [], []

    def parse(text):
        # The two fixture front matters use only plain, single-line fields.
        _, header, body = text.split("---", 2)
        return dict(line.split(": ", 1) for line in header.strip().splitlines()), body

    for path in sorted(skills.glob("*/*/SKILL.md")):
        data = path.read_bytes()
        meta, _ = parse(data.decode("utf-8"))
        rel = path.relative_to(skills).as_posix()
        st = path.stat()
        digest = hashlib.blake2b(data, digest_size=16).hexdigest()
        manifest[rel] = (st.st_mtime_ns, st.st_size, st.st_ino, st.st_ctime_ns, digest)
        entries.append({"rel": rel, "frontmatter_name": meta["name"]})
        # Retain hidden entries on disk. Only the prompt grants visibility.
        if "platforms" not in meta:
            advertised.append(meta["name"])
    snapshot = {"version": 5, "manifest": manifest, "skills": entries}
    (profile / ".skills_prompt_snapshot.json").write_text(json.dumps(snapshot))
    versions = tuple((rel, *fields) for rel, fields in manifest.items())
    prompt = json.dumps(advertised)
    builder = SimpleNamespace(_SKILLS_PROMPT_CACHE_LOCK=threading.Lock(),
                              _SKILLS_PROMPT_CACHE={(str(skills), (), versions): prompt})
    sys.modules.update({
        "hermes_constants": SimpleNamespace(get_hermes_home=lambda: profile),
        "agent": SimpleNamespace(prompt_builder=builder),
        "agent.skills_index_delta": SimpleNamespace(index_entries=json.loads),
        "agent.skill_utils": SimpleNamespace(parse_frontmatter=parse),
    })
    return prompt


def _synthetic(app):
    def offline(event, args):
        if event in {"socket.connect", "socket.getaddrinfo", "socket.sendto"}:
            raise PermissionError("offline fixture")
    sys.addaudithook(offline)
    profile = Path.home() / ".hermes"
    if (not Path.home().name.startswith("mosaico-skill-") or Path.home() != Path.cwd()
            or profile.is_symlink() or any(profile.iterdir())):
        raise RuntimeError("Synthetic test requires an empty temporary profile")
    skill = profile / "skills/category/on-disk-name"
    refs = skill / "references"
    refs.mkdir(parents=True)
    main = skill / "SKILL.md"
    main.write_text("---\nname: demo\ndescription: Demo for tests\ndeps: [mock-dep]\n---\n"
                    "Literal ${HERMES_SESSION_ID} and !`echo not-run`\n")
    (refs / "guide.md").write_text("演示说明")
    (skill / "scripts").mkdir()
    (skill / "scripts/demo.py").write_text("raise AssertionError('do not run me')")
    hidden = skill.parent / "hidden"
    hidden.mkdir()
    (hidden / "SKILL.md").write_text("---\nname: hidden\nplatforms: [unsupported]\n---\nNot available.")
    if app is None:
        prompt = _fixture_index(profile)
    else:
        sys.path.insert(0, str(app))
        import hermes_bootstrap  # noqa: F401
        from agent.safe_worker_policy import _bind_worker_config
        _bind_worker_config({"skills": {"inline_shell": True}, "plugins": {"enabled": []}})
        from agent.prompt_builder import build_skills_system_prompt
        prompt = build_skills_system_prompt(available_tools={"skills_list", "skill_view"})
    from agent.skills_index_delta import index_entries
    assert "demo" in index_entries(prompt) and "hidden" not in index_entries(prompt)
    usage = profile / "skills/.usage.json"
    initial = usage.read_bytes() if usage.exists() else None

    def read(**args):
        return json.loads(read_skill({"name": "demo", **args}))

    with patch("subprocess.run") as runner, patch("subprocess.Popen") as popen:
        info = read()
        assert info["success"] and "${HERMES_SESSION_ID}" in info["content"]
        assert "!`echo not-run`" in info["content"]
        assert info["linked_files"]["references"] == ["references/guide.md"]
        assert read(file_path="references/guide.md")["content"] == "演示说明"
        assert read(file_path="scripts/demo.py")["content"].startswith("raise AssertionError")
        assert not read(name="on-disk-name")["success"]
        assert not read(name="hidden")["success"]
        runner.assert_not_called()
        popen.assert_not_called()
    assert (usage.read_bytes() if usage.exists() else None) == initial
    assert not (profile / ".env").exists()

    outside = profile / "outside.txt"
    outside.write_text("outside marker")
    (refs / "link.txt").symlink_to(outside)
    (refs / "dir").symlink_to(profile, target_is_directory=True)
    os.link(outside, refs / "hard.txt")
    (refs / "binary.txt").write_bytes(b"foo\x00bar")
    (refs / "invalid.md").write_bytes(b"\xff\xfa")
    (refs / "sample.md").write_text("password = synthetic-test-value")
    (refs / "oversize.md").write_text("a" * (512 * 1024 + 1))
    os.mkfifo(refs / "pipe.txt")
    for child in ("link.txt", "dir/outside.txt", "hard.txt", "binary.txt", "invalid.md",
                  "sample.md", "oversize.md", "pipe.txt"):
        result = read(file_path="references/" + child)
        assert not result["success"] and "outside marker" not in str(result)
    main.write_text("replaced after indexing")
    assert not read()["success"]
    assert not read(file_path="references/guide.md")["success"]


if __name__ == "__main__":
    if len(sys.argv) in (2, 3) and sys.argv[1] == "--synthetic":
        _synthetic(Path(sys.argv[2]) if len(sys.argv) == 3 else None)
    else:
        unittest.main(verbosity=2)
