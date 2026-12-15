#!/usr/bin/env python3
"""Provision one private, offline TTS runtime from locally authorized inputs."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile


HOME = Path.home()
STATE = HOME / "Library/Application Support/Jesnieco Voice"
TARGET = STATE / "jesnieco-tts"
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bridge"))
from tts_worker import reference_files

PACKAGES = "lib/python3.11/site-packages"
PINNED = {
    "model/model.safetensors": "ac973aa38ec79d4b4b52bf858948f0d47dd909aa4bcd383f5b900e277410fdb5",
    "model/speech_tokenizer/model.safetensors": "836b7b357f5ea43e889936a3709af68dfe3751881acefe4ecf0dbd30ba571258",
}
METADATA = """
import importlib.metadata as md, json, sys
print(json.dumps([sys.base_prefix, sys.path, sys.version.split()[0],
                  {p.name:p.version for p in md.distributions()}]))
"""
SMOKE = """
from pathlib import Path
import sys
def offline(event, args):
    if event in ('socket.connect', 'socket.getaddrinfo'):
        raise RuntimeError("offline synthesis attempted network access")
sys.addaudithook(offline)
import numpy as np
import mlx.core as mx
from mlx_audio.tts.utils import load_model
model = load_model(str(Path.cwd() / "model"))
mx.random.seed(121)
chunks = model.generate(text="你好，这是一段用于检查本地语音合成的测试语音。",
                        language="Chinese", ref_audio="reference.wav",
                        ref_text=Path("reference.txt").read_text(encoding="utf-8-sig").strip(),
                        max_tokens=280, temperature=.7, verbose=False)
audio = np.concatenate([np.asarray(c.audio, dtype="float32").reshape(-1) for c in chunks])
if (model.sample_rate != 24000 or len(audio) < model.sample_rate or
        not np.isfinite(audio).all() or np.abs(audio).max() < .01):
    raise RuntimeError("本地语音试合成异常")
print(f"离线试音通过 {mx.default_device()} {model.sample_rate} Hz {len(audio)/model.sample_rate:.2f}s")
"""


def digest(file):
    h = hashlib.sha256()
    with file.open("rb") as f:
        for block in iter(lambda: f.read(2**20), b""):
            h.update(block)
    return h.hexdigest()


def private(path):
    s = path.lstat()
    if s.st_uid != os.getuid() or s.st_mode & 0o077 or not (
        stat.S_ISDIR(s.st_mode) or (stat.S_ISREG(s.st_mode) and s.st_nlink == 1)
    ):
        raise RuntimeError(f"非独立私有文件或目录 {path}")


def metadata(python):
    raw = subprocess.check_output([python, "-I", "-B", "-c", METADATA], timeout=20)
    base, paths, version, packages = json.loads(raw)
    names = {k.lower().replace("_", "-"): v for k, v in packages.items()}
    if not version.startswith("3.11.") or names.get("mlx-audio") != "0.6.8":
        raise RuntimeError("请准备独立的 Python 3.11 和 MLX Audio 0.6.8 环境")
    return Path(base), paths, {"python": version, "packages": packages}


def copy_tree(source, dest):
    # 不复制虚拟环境的启动脚本、绝对路径、下载缓存或字节码。
    dest.mkdir(parents=True)
    for item in source.iterdir():
        if item.name in {".cache", ".gitattributes", ".DS_Store", "__pycache__", "pkgconfig",
                         "site-packages", "_virtualenv.pth", "_virtualenv.py"} or item.suffix == ".pyc":
            continue
        if item.is_symlink():
            raise RuntimeError(f"不复制软链接 {item}")
        target = dest / item.name
        if item.is_dir():
            copy_tree(item, target)
        elif item.is_file():
            shutil.copyfile(item, target)
            if item.stat().st_mode & stat.S_IXUSR:
                target.chmod(0o700)
        else:
            raise RuntimeError(f"只允许普通文件 {item}")


def prepare(root, args):
    python = args.env / "bin/python"
    base, _, original = metadata(python)
    for source, name in ((args.wav, "reference.wav"), (args.text, "reference.txt")):
        if source.is_symlink() or not source.is_file() or source.stat().st_size > 8 << 20:
            raise ValueError("请提供本地普通文件")
        shutil.copyfile(source, root / name)
    reference_files(root)
    (root / "env/bin").mkdir(parents=True)
    shutil.copyfile(python.resolve(strict=True), root / "env/bin/python").chmod(0o700)
    copy_tree(base / "lib", root / "env/lib")
    copy_tree(args.env / PACKAGES, root / "env" / PACKAGES)
    if metadata(root / "env/bin/python")[2] != original:
        raise RuntimeError("独立语音环境与输入依赖版本不一致")
    copy_tree(args.model, root / "model")


def verify(root, new):
    private(root)
    for path in root.rglob("*"):
        private(path)
    _, _, hashes = reference_files(root)
    python = root / "env/bin/python"
    hashes["env/bin/python"] = digest(python)
    hashes.update({str(p.relative_to(root)): digest(p) for p in (root / "model").rglob("*") if p.is_file()})
    if any(hashes.get(name) != checksum for name, checksum in PINNED.items()):
        raise RuntimeError("模型权重不匹配")
    manifest = root / "manifest.json"
    previous = None if new else json.loads(manifest.read_text())
    if not new and previous.get("sha256") != hashes:
        raise RuntimeError("本地语音文件校验失败，已保留原文件")
    base, paths, info = metadata(python)
    if base != root / "env" or any(not Path(p).resolve().is_relative_to(base) for p in paths):
        raise RuntimeError("Python 仍依赖外部运行环境")
    info["sha256"] = hashes
    if not new and previous != info:
        raise RuntimeError("现有运行环境已变化，保留原文件")
    with tempfile.TemporaryDirectory(dir=root) as scratch:
        env = {"HOME": scratch, "TMPDIR": scratch, "PATH": "/usr/bin:/bin",
               "HF_HOME": scratch, "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1",
               "HF_HUB_DISABLE_TELEMETRY": "1"}
        subprocess.run([python, "-I", "-B", "-c", SMOKE], cwd=root, env=env,
                       check=True, timeout=120)
    if new:
        with manifest.open("x") as stream:
            json.dump(info, stream, sort_keys=True, indent=2)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env", type=Path, help="Trusted local Python 3.11 virtual environment")
    parser.add_argument("--model", type=Path, help="Local Qwen3-TTS 1.7B Base MLX 4-bit model")
    parser.add_argument("--wav", type=Path, help="Authorized 24 kHz mono PCM16 WAV")
    parser.add_argument("--text", type=Path, help="Matching UTF-8 transcript file")
    args = parser.parse_args()
    os.umask(0o077)
    if os.path.lexists(TARGET):
        if any(vars(args).values()):
            parser.error("现有环境仅支持无参数校验，请先单独备份并移走原运行目录")
        private(STATE)
        verify(TARGET, new=False)
        print("已核验本地语音环境")
        return
    if not all(vars(args).values()):
        parser.error("首次安装需要 --env、--model、--wav 和 --text")
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    private(STATE)
    with tempfile.TemporaryDirectory(dir=STATE, prefix=".jesnieco-tts-") as tmp:
        root = Path(tmp) / TARGET.name
        root.mkdir(mode=0o700)
        prepare(root, args)
        verify(root, new=True)
        if os.path.lexists(TARGET):
            raise FileExistsError(TARGET)
        root.rename(TARGET)
    print("已准备本地语音环境")


if __name__ == "__main__":
    main()
