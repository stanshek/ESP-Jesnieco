"""Local oMLX model IDs only. No endpoint or credential in models.json."""
import json
import os
from pathlib import Path
import re
import stat

BASE = 'http://127.0.0.1:8000/v1'


def _private_text(path):
    if path.parent.is_symlink():
        raise PermissionError('Private model directory required')
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_nlink != 1 or stat.S_IMODE(info.st_mode) not in (0o400, 0o600)):
            raise PermissionError('Use mode 0600 on private model files')
        raw = stream.read(4097)
    if len(raw) > 4096:
        raise ValueError('Invalid model file size')
    return raw.decode('utf-8')


def validate_model(value):
    part = r'[A-Za-z0-9][A-Za-z0-9._-]*'
    if (not isinstance(value, str) or len(value) > 128 or '..' in value
            or not re.fullmatch(rf'{part}(?:/{part})?', value)):
        raise ValueError('Invalid local model ID')
    return value


def load_models():
    path = Path.home() / 'Library/Application Support/Jesnieco Voice/models.json'
    try:
        text = _private_text(path)
    except FileNotFoundError:
        return {'asr': 'local-asr', 'vision': 'local-vision'}

    def unique(pairs):
        if len(dict(pairs)) != len(pairs):
            raise ValueError('Duplicate model key')
        return dict(pairs)

    data = json.loads(text, object_pairs_hook=unique)
    if not isinstance(data, dict) or set(data) != {'asr', 'vision'}:
        raise ValueError('models.json requires exactly asr and vision')
    return {key: validate_model(value) for key, value in data.items()}


def local_url(url, route):
    """Check the target before reading any credential, including in test clients."""
    if route not in ('audio/transcriptions', 'chat/completions'):
        raise ValueError('Invalid model route')
    match = re.fullmatch(r'http://127\.0\.0\.1:([1-9][0-9]{0,4})/v1/' + route, url)
    if not match or int(match[1]) > 65535:
        raise ValueError('Loopback model endpoint required')
    return url


class _LocalToken:
    def read_text(self):
        value = _private_text(Path.home() / '.omlx/agent-api-key').removesuffix('\n').removesuffix('\r')
        if not re.fullmatch('[!-~]+', value):
            raise ValueError('Invalid local model credential')
        return value


MODELS = load_models()
LOCAL_TOKEN = _LocalToken()
