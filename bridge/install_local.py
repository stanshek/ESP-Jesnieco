"""Explicit local installation. Rollback snapshots contain executable code only."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import plistlib
import re
import shutil
import subprocess
import tempfile

from camera_text import build_camera_text
from tts_worker import verified_reference
from voice_server import STATE, device_key

LABEL = 'local.jesnieco.hermes-voice'
BASE = Path(__file__).resolve().parent
CORE = ('pin_access.py', 'native_gateway.py', 'token_usage.py', 'pin_server.py', 'voice_server.py')
CAMERA = ('CameraText', 'camera_text.py') + CORE
TEAM = CAMERA + ('collab_codex.py', 'collab_local.py', 'collab_t3.py', 'collab_remote.py', 'team_status.py')
VOICE = TEAM + ('jesnieco_tts.py', 'tts_worker.py')
PRE_CONFIG = VOICE + ('work_center.py', 'collab_apps.py', 'quota_sources.py')
FILES = PRE_CONFIG + ('model_config.py',)


def check_tts(state):
    """Inspect the preprovisioned runtime without running it or copying private assets."""
    root = state / 'jesnieco-tts'

    def require(name, *, directory=False):
        path = root / name
        if path.is_symlink() or not (path.is_dir() if directory else path.is_file()):
            raise ValueError(f'Missing or invalid TTS dependency: {name}')
        info = path.stat()
        if info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise PermissionError(f'Private TTS dependency required: {name}')
        if not directory and not info.st_size:
            raise ValueError(f'Empty TTS dependency: {name}')
        return path

    for name in ('.', 'env', 'env/bin', 'model', 'model/speech_tokenizer'):
        require(name, directory=True)
    if not os.access(require('env/bin/python'), os.X_OK):
        raise PermissionError('TTS interpreter is not executable')
    for name in ('model.safetensors', 'speech_tokenizer/model.safetensors',
                 'speech_tokenizer/config.json', 'tokenizer_config.json', 'vocab.json', 'merges.txt'):
        require('model/' + name)
    config = json.loads(require('model/config.json').read_text())
    if not isinstance(config, dict) or config.get('tts_model_type') != 'base':
        raise ValueError('Expected the base TTS model')
    verified_reference(root)
    hashes = json.loads(require('manifest.json').read_bytes())['sha256']
    checked = {'reference.wav', 'reference.txt'}
    for path in [root / 'env/bin/python', *(root / 'model').rglob('*')]:
        if path.is_symlink():
            raise ValueError('Invalid TTS dependency')
        if path.is_file():
            name = str(path.relative_to(root))
            with require(name).open('rb') as stream:
                if hashlib.file_digest(stream, 'sha256').hexdigest() != hashes.get(name):
                    raise ValueError('TTS dependency integrity check failed')
            checked.add(name)
    if set(hashes) != checked:
        raise ValueError('Incomplete TTS dependency tree')


def components(directory):
    found = set()
    for name in FILES:
        path = directory / name
        if path.is_symlink() or (path.exists() and not path.is_file()):
            raise ValueError('Invalid component path')
        if path.is_file():
            found.add(name)
    if found and found not in (set(CORE), set(CAMERA), set(TEAM), set(VOICE), set(PRE_CONFIG), set(FILES)):
        raise ValueError('Incomplete service code')
    if found and 'model_config.py' not in found and 'from model_config import' in (directory / 'voice_server.py').read_text():
        raise ValueError('Missing model configuration module')
    return found


def prepare(state, stage, rollback=None):
    if rollback:
        if not re.fullmatch(r'bridge-rollback-[a-z0-9_]{8}', rollback):
            raise ValueError('Invalid rollback name')
        source = state / rollback
        if source.is_symlink() or not source.is_dir() or source.stat().st_mode & 0o077:
            raise ValueError('Invalid rollback directory')
        names = components(source)
        if not names:
            raise ValueError('Empty rollback snapshot')
    else:
        source = BASE
        names = FILES[1:]
    if 'jesnieco_tts.py' in names:
        check_tts(state)
    for name in names:
        src = source / name
        if src.is_symlink() or not src.is_file():
            raise ValueError('Missing component')
        shutil.copyfile(src, stage / name)
        (stage / name).chmod(0o700 if name == 'CameraText' else 0o600)
        if name.endswith('.py'):
            compile((stage / name).read_text(), name, 'exec')
    if not rollback:
        build_camera_text(stage)
    replacement = components(stage)
    if replacement != (names if rollback else set(FILES)):
        raise ValueError('Incomplete staged service')
    return replacement


def install(state, launch, *, update=False, rollback=None):
    current = components(state)
    if current and not (update or rollback):
        raise ValueError('Prior service exists, use --update')
    with tempfile.TemporaryDirectory(dir=state) as directory:
        stage = Path(directory)
        replacement = prepare(state, stage, rollback)
        # Snapshot only the previous runtime files, never the directory,
        # verifier, credentials, environment, log files or session state.
        backup = Path(tempfile.mkdtemp(prefix='bridge-rollback-', dir=state)) if current else None
        if backup:
            for name in current:
                shutil.copy2(state / name, backup / name)
            print('Previous service code:', backup.name, flush=True)
        try:
            # Publish dependencies before the entry point. Each replacement
            # is atomic on the state volume, with a snapshot for the full set.
            for name in sorted(replacement, key=lambda n: (n == 'voice_server.py', n)):
                os.replace(stage / name, state / name)
            # Components absent in an older version stay in the snapshot.
            for name in current - replacement:
                os.replace(state / name, stage / name)
            launch()
        except BaseException:
            for name in current:
                shutil.copy2(backup / name, stage / name)
                os.replace(stage / name, state / name)
            for name in replacement - current:
                if (state / name).is_file():
                    os.replace(state / name, stage / name)
            raise


def main():
    parser = argparse.ArgumentParser()
    options = parser.add_mutually_exclusive_group()
    options.add_argument('--update', action='store_true')
    options.add_argument('--rollback', metavar='SNAPSHOT')
    args = parser.parse_args()
    os.umask(0o077)
    if STATE.is_symlink() or STATE.stat().st_mode & 0o077 or STATE.stat().st_uid != os.getuid():
        raise PermissionError('Private service directory required')
    device_key()
    domain = 'gui/' + str(os.getuid())
    plist = Path.home() / 'Library/LaunchAgents' / (LABEL + '.plist')
    settings = {
        'Label': LABEL, 'ProgramArguments': [str(STATE/'env/bin/python'), '-E', '-s', '-B', str(STATE/'voice_server.py')],
        'RunAtLoad': True, 'KeepAlive': True, 'ThrottleInterval': 15, 'WorkingDirectory': str(STATE),
        'EnvironmentVariables': {'PATH': '/usr/bin:/bin:/opt/homebrew/bin', 'HOME': str(Path.home()), 'LANG': 'zh_CN.UTF-8'},
        'StandardOutPath': '/dev/null', 'StandardErrorPath': '/dev/null', 'Umask': 63,
    }
    if plist.is_symlink() or (plist.exists() and plistlib.loads(plist.read_bytes()) != settings):
        raise ValueError('Launch agent configuration differs')

    def launch():
        if plist.is_file():
            subprocess.run(['launchctl', 'kickstart', '-k', domain + '/' + LABEL], check=True)
        else:
            with plist.open('xb') as out:
                plistlib.dump(settings, out)
            subprocess.run(['launchctl', 'bootstrap', domain, str(plist)], check=True)

    install(STATE, launch, update=args.update, rollback=args.rollback)


if __name__ == '__main__':
    main()
