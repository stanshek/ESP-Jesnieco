"""Assemble the official workspace and Jesnieco only on local disk."""
import fnmatch
import hashlib
import json
import os
from pathlib import Path
import subprocess
import time

ROOT = Path(__file__).resolve().parents[1]
FRAMEWORK = ROOT.parent / 'esp-mosaico-vibe'
FIRMWARE = ROOT / 'firmware'
CACHE = Path.home() / 'Library/Caches/ESP-Jesnieco-Build'
WORK = CACHE / FRAMEWORK.name
# This is the existing Gateway / build path, never an editable source directory.
APP = Path('projects/jesnieco')
SKIP = ('.git', '.gateway', '.codex-runs', '.mosaico-state', '.DS_Store',
        'managed_components', '__pycache__', '.venv', 'sdkconfig', 'sdkconfig.old',
        '.env', '.env.*', '*.pem', '*.key', '*.pyc', '*.log', '*.dSYM')
BUILD_DIRS = ('build', 'build-*', 'build_*', 'cmake-build-*')


def source_files(root, prefix):
    def skip(name):
        return any(fnmatch.fnmatchcase(name, pat) for pat in SKIP)
    for path, dirs, files in os.walk(root):
        rel = Path(path).relative_to(root)
        # Leave sibling projects and their local data out of this workspace.
        dirs[:] = [] if prefix == Path('.') and rel == Path('projects') else [
            d for d in dirs if not skip(d) and not any(
                fnmatch.fnmatchcase(d, pattern) for pattern in BUILD_DIRS)]
        for name in files:
            if not skip(name):
                yield str(prefix / rel / name)


def prepare():
    os.umask(0o077)
    if not (FIRMWARE / 'main/main.c').is_file() or not (FRAMEWORK / 'mosaico.py').is_file():
        raise RuntimeError('Expected ESP-Jesnieco/firmware and sibling esp-mosaico-vibe')
    CACHE.mkdir(mode=0o700, parents=True, exist_ok=True)
    if any(p.is_symlink() for p in (CACHE, WORK, WORK / 'projects', WORK / APP)) or ' ' in str(CACHE):
        raise RuntimeError('Invalid build cache directory')
    manifest = CACHE / 'source-list.json'
    defaults = sorted(FIRMWARE.glob('sdkconfig*.defaults'))
    fingerprint = hashlib.sha256(b''.join(f.read_bytes() for f in defaults)).hexdigest()
    previous = CACHE / 'defaults.sha256'
    sources = [(FRAMEWORK, Path('.')), (FIRMWARE, APP)]
    included = {item for root, prefix in sources for item in source_files(root, prefix)}
    # Preserve cached builds intact if a source disappears. Never delete local files.
    if WORK.exists() and (not manifest.is_file() or
                          set(json.loads(manifest.read_text())) - included):
        WORK.rename(CACHE / f'previous-{time.time_ns()}')
    if previous.exists() and previous.read_text() != fingerprint:
        config = WORK / APP / 'build/sdkconfig'
        if config.is_file():
            config.rename(CACHE / f'sdkconfig-{time.time_ns()}')
    for root, prefix in sources:
        destination = WORK / prefix
        destination.mkdir(parents=True, exist_ok=True)
        args = ['/usr/bin/rsync', '-a', '--checksum']
        for pattern in SKIP:
            args += ['--exclude', pattern]
        for pattern in BUILD_DIRS:
            args += ['--exclude', pattern + '/']
        if root == FRAMEWORK:
            args += ['--exclude', '/projects/*/']
        subprocess.run([*args, str(root) + '/', str(destination) + '/'], check=True)
    manifest.write_text(json.dumps(sorted(included)))
    previous.write_text(fingerprint)
    print(WORK)


if __name__ == '__main__':
    prepare()
