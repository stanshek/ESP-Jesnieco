"""Read inert text for skill_view, without entering Hermes' activation handler.

Only the current worker's advertised, local SKILL.md files qualify. Do not
discover plugins, rescan other profiles, render templates or run setup hooks.
"""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import stat


_GROUPS = ("references", "templates", "assets", "scripts")
_TEXT = {".md", ".txt", ".rst", ".tex", ".csv", ".json", ".yaml", ".yml",
         ".toml", ".sh", ".bash", ".py", ".js", ".ts", ".rb"}
_SENSITIVE = re.compile(
    r"(?i)(?:^|[./_ -])(?:env|passw(?:or)?ds?|pwd|credentials?|secrets?|"
    r"(?:api|private|access|secret|ssh)[_ -]?keys?|keys?|tokens?|auth|oauth|"
    r"cookies?|keychain|id_(?:rsa|dsa|ecdsa|ed25519)|netrc|密码|凭据|密钥)(?:$|[./_ -])"
)
_SECRET = re.compile(
    r"(?i)-----BEGIN [^\r\n]*PRIVATE KEY|\b(?:sk|ghp|github_pat|xox[baprs]|tvly)[-_][\w-]{10,}|"
    r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b|\bbearer\s+[a-z0-9._~-]{10,}|"
    r"\beyJ[\w-]+\.eyJ[\w-]+\.[\w-]+|\b[a-f0-9]{48,}\b|"
    r"\b[a-z][a-z0-9+.-]*://[^\s/@:]+:[^\s/@]+@|"
    r'''(?:password|passwd|secret|token|api[_-]?key|access[_-]?key|密码|凭据|密钥)["']?\s*[:=]\s*["']?[\w./+-]{4,}'''
)
_DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_FILE = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
_MAX_FILE = 512 * 1024


def _path(value):
    if type(value) is not str or not 1 <= len(value) <= 240 or _SENSITIVE.search(value):
        return False
    parts = value.split("/")
    return len(parts) <= 8 and all(
        re.fullmatch(r"[\w+-][\w+. -]{0,119}", p) and p.rstrip(" .") == p for p in parts
    )


def _attachment(value):
    return (_path(value) and value.partition("/")[0] in _GROUPS and "/" in value
            and Path(value).suffix.lower() in _TEXT)


def is_skill_request(args: dict) -> bool:
    """A pure shape check, also usable in the non-Hermes authorization process."""
    return (type(args) is dict and not args.keys() - {"name", "file_path"}
            and _path(args.get("name"))
            and ("file_path" not in args or _attachment(args["file_path"])))


@contextmanager
def _directory(parent, parts):
    """Walk relative to an already opened directory. Never follow a symlink."""
    fd = os.dup(parent)
    try:
        for part in parts:
            if not part or "/" in part or part in (".", ".."):
                raise ValueError
            child = os.open(part, _DIR, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def _regular(parent, name, limit):
    st = os.stat(name, dir_fd=parent, follow_symlinks=False)
    if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or not 0 < st.st_size <= limit:
        raise ValueError
    return st


def _read(parent, name, limit, signature=None):
    before = _regular(parent, name, limit)
    fd = os.open(name, _FILE, dir_fd=parent)
    with os.fdopen(fd, "rb") as stream:
        current = os.fstat(fd)
        if not os.path.samestat(before, current) or current.st_nlink != 1:
            raise ValueError
        info = (current.st_mtime_ns, current.st_size, current.st_ino, current.st_ctime_ns)
        if signature is not None and signature[:4] != info:
            raise ValueError
        data = stream.read(limit + 1)
        after = os.fstat(fd)
        if len(data) != current.st_size or len(data) > limit or after.st_ctime_ns != current.st_ctime_ns:
            raise ValueError
    if signature is not None and signature != (*info, hashlib.blake2b(data, digest_size=16).hexdigest()):
        raise ValueError
    return data.decode("utf-8-sig")


def _index(profile, home, name):
    # The installed Hermes 5th-generation snapshot maps frontmatter aliases to
    # local paths. Check membership and the file digest against the *in-memory*
    # prompt. A stale or forged disk index alone cannot authorize a new path.
    from agent import prompt_builder
    from agent.skills_index_delta import index_entries
    from hermes_constants import get_hermes_home

    if get_hermes_home() != home:
        raise ValueError
    with prompt_builder._SKILLS_PROMPT_CACHE_LOCK:
        key, prompt = next(reversed(prompt_builder._SKILLS_PROMPT_CACHE.items()))
    if key[0] != str(home / "skills") or name not in index_entries(prompt):
        raise ValueError
    versions = {rel: tuple(version) for rel, *version in key[2]}
    snapshot = json.loads(_read(profile, ".skills_prompt_snapshot.json", 8 * 1024 * 1024))
    if snapshot["version"] != 5:
        raise ValueError
    matches = []
    for row in snapshot["skills"]:
        rel = row["rel"]
        advertised = row.get("frontmatter_name") or row.get("skill_name")
        if (rel.rpartition("/")[0] if "/" in name else advertised) == name:
            matches.append(rel)
    if len(matches) != 1:
        raise ValueError
    rel = matches[0]
    if not _path(rel) or not rel.endswith("/SKILL.md") or len(versions[rel]) != 5:
        raise ValueError
    if list(versions[rel]) != snapshot["manifest"][rel]:
        raise ValueError
    return rel, versions[rel]


def _linked(skill):
    """List only safe candidate names. The actual read repeats all checks."""
    found = {}
    pending = list(reversed(_GROUPS))
    seen = 0
    while pending and seen < 200:
        folder = pending.pop()
        try:
            with _directory(skill, folder.split("/")) as base, os.scandir(base) as entries:
                for entry in entries:
                    seen += 1
                    if seen > 200:
                        break
                    rel = f"{folder}/{entry.name}"
                    if not _path(rel):
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        pending.append(rel)
                    elif _attachment(rel) and entry.is_file(follow_symlinks=False):
                        try:
                            _regular(base, entry.name, _MAX_FILE)
                        except (OSError, ValueError):
                            continue
                        found.setdefault(rel.partition("/")[0], []).append(rel)
                        if sum(map(len, found.values())) >= 32:
                            return found
        except (OSError, ValueError):
            continue
    return found


def _text(content):
    if not content.strip() or _SECRET.search(content) or re.search(
            r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]", content):
        raise ValueError
    return content


def read_skill(args: dict) -> str:
    """Return a normal registry result. Never fall back to native skill_view."""
    try:
        if not is_skill_request(args):
            raise ValueError
        name = args["name"]
        home = Path.home() / ".hermes"
        root = os.open(home.parent, _DIR)
        try:
            with _directory(root, [".hermes"]) as profile:
                rel, signature = _index(profile, home, name)
                with _directory(profile, ["skills", *rel.split("/")[:-1]]) as skill:
                    content = _text(_read(skill, "SKILL.md", _MAX_FILE, signature))
                    if "/" not in name:
                        from agent.skill_utils import parse_frontmatter
                        frontmatter, _ = parse_frontmatter(content)
                        if frontmatter.get("name", rel.split("/")[-2]) != name:
                            raise ValueError
                    result = {"success": True, "name": name, "read_only": True}
                    if "file_path" in args:
                        item = args["file_path"]
                        *parts, filename = item.split("/")
                        with _directory(skill, parts) as base:
                            content = _text(_read(base, filename, _MAX_FILE))
                        result["file"] = item
                    else:
                        result["linked_files"] = _linked(skill) or None
        finally:
            os.close(root)
        result["content"] = content[:12000]
        result["truncated"] = len(content) > 12000
        return json.dumps(result, ensure_ascii=False)
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, IndexError,
            StopIteration, AttributeError, ImportError):
        return json.dumps({"success": False, "error": "该技能或附属文件不在可安全读取的文本范围内。"},
                          ensure_ascii=False)
