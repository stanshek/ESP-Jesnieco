"""Device PIN enrollment and short-lived voice sessions on Bridge.

Keep one PinAccess instance in the service. The local operator can arm initial
enrollment from a separate process. Only the device-authenticated handler may
submit PINs. Verification is CPU-bound and belongs on a worker thread.
"""
from contextlib import contextmanager, ExitStack
import fcntl
import hashlib
import hmac
import json
import math
import os
from pathlib import Path
import re
import secrets
import stat
import sys
import threading
import time

IDLE_SECONDS = 15 * 60
ENROLL_SECONDS = 10 * 60
_FILE = 'pin-access.json'
_MAX_RECORD = 1024
_PIN = re.compile(rb'[0-9]{6}')
_TOKEN = re.compile(r'[0-9a-f]{64}')


def _derive(pin, salt):
    return hashlib.scrypt(pin, salt=salt, n=2**17, r=8, p=1,
                          maxmem=192 * 1024**2, dklen=32).hex()


@contextmanager
def _exclusive(state):
    """Anchor all operations to the same private directory, including flock."""
    path = Path(os.path.abspath(state))
    # The system /var and /tmp aliases on macOS include the temporary test home.
    if sys.platform == 'darwin' and path.parts[1:2] in (('tmp',), ('var',)):
        path = Path('/private') / path.relative_to('/')
    with ExitStack() as stack:
        fd = None
        for part in path.parts:
            fd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            stack.callback(os.close, fd)
        info = os.fstat(fd)
        if info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise PermissionError('Private PIN directory required')
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield fd


def _read(directory):
    try:
        fd = os.open(_FILE, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    except FileNotFoundError:
        return None
    try:
        st = os.fstat(fd)
        if (not stat.S_ISREG(st.st_mode) or st.st_uid != os.geteuid() or st.st_nlink != 1
                or stat.S_IMODE(st.st_mode) != 0o600 or not 0 < st.st_size <= _MAX_RECORD):
            raise PermissionError('Invalid PIN state file')
        data = os.read(fd, _MAX_RECORD + 1)
    finally:
        os.close(fd)
    obj = json.loads(data)
    if (type(obj) is not dict or obj.get('version') != 1
            or type(obj.get('until')) not in (int, float)
            or not math.isfinite(obj['until']) or obj['until'] < 0):
        raise ValueError('Invalid PIN state')
    if set(obj) == {'version', 'until', 'armed'} and obj['armed'] is True:
        return obj
    if (set(obj) != {'version', 'until', 'salt', 'digest', 'failures'}
            or type(obj['failures']) is not int or not 0 <= obj['failures'] <= 9
            or type(obj['salt']) is not str or not re.fullmatch('[0-9a-f]{32}', obj['salt'])
            or type(obj['digest']) is not str or not _TOKEN.fullmatch(obj['digest'])):
        raise ValueError('Invalid PIN verifier')
    return obj


def _store(directory, record):
    name = '.pin-' + secrets.token_hex(16)
    fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                 0o600, dir_fd=directory)
    try:
        with os.fdopen(fd, 'wb') as out:
            os.fchmod(out.fileno(), 0o600)
            out.write(json.dumps(record, allow_nan=False).encode('ascii'))
            out.flush()
            os.fsync(out.fileno())
        os.replace(name, _FILE, src_dir_fd=directory, dst_dir_fd=directory)
        os.fsync(directory)
    finally:
        try:
            os.unlink(name, dir_fd=directory)
        except FileNotFoundError:
            pass


def _status(record):
    if record is None:
        return 403
    if record.get('armed'):
        return 201 if 0 < record['until'] - time.time() <= ENROLL_SECONDS else 403
    return 200


class PinAccess:
    def __init__(self, state: Path):
        self._state = Path(state)
        self._mutex = threading.RLock()
        self._token = ''
        self._generation = 0
        self._deadline = self._wall_deadline = 0.

    def arm(self) -> bool:
        """Local-only. Existing verifiers and damaged records cannot be overwritten."""
        with self._mutex:
            try:
                with _exclusive(self._state) as directory:
                    if _status(_read(directory)) == 200:
                        return False
                    self._clear()
                    _store(directory, {'version': 1, 'armed': True, 'until': time.time() + ENROLL_SECONDS})
                    return True
            except (OSError, ValueError, OverflowError, RecursionError):
                self._clear()
                return False

    def status(self) -> int:
        """200 configured, 201 enrollment open, 403 unavailable or expired."""
        with self._mutex:
            try:
                with _exclusive(self._state) as directory:
                    status = _status(_read(directory))
            except (OSError, ValueError, OverflowError, RecursionError):
                status = 403
            if status != 200:
                self._clear()
            return status

    def unlock(self, pin: bytes, enroll: bool = False) -> tuple[int, str]:
        """Return only a status and, on success, a new unpredictable session."""
        if type(pin) is not bytes or not _PIN.fullmatch(pin) or type(enroll) is not bool:
            return 401, ''
        with self._mutex:
            try:
                with _exclusive(self._state) as directory:
                    record = _read(directory)
                    status = _status(record)
                    if status == 403:
                        self._clear()
                        return 403, ''
                    if (status == 201) != enroll:
                        return 409, ''
                    if enroll:
                        salt = secrets.token_bytes(16)
                        digest = _derive(pin, salt)
                        if _status(record) != 201:
                            return 403, ''
                        _store(directory, {'version': 1, 'salt': salt.hex(), 'digest': digest,
                                           'failures': 0, 'until': 0.})
                    else:
                        if time.time() < record['until']:
                            return 429, ''
                        actual = _derive(pin, bytes.fromhex(record['salt']))
                        if not hmac.compare_digest(actual, record['digest']):
                            failures = min(9, record['failures'] + 1)
                            delay = 0 if failures < 5 else min(900, 60 << (failures - 5))
                            record.update(failures=failures, until=time.time() + delay if delay else 0.)
                            _store(directory, record)
                            return (429 if delay else 401), ''
                        if record['failures']:
                            record.update(failures=0, until=0.)
                            _store(directory, record)
                    self._token = secrets.token_hex(32)
                    self._generation += 1
                    self._touch()
                    return 200, self._token
            except (OSError, ValueError, OverflowError, RecursionError, MemoryError):
                self._clear()
                return 403, ''

    def _touch(self):
        self._deadline = time.monotonic() + IDLE_SECONDS
        self._wall_deadline = time.time() + IDLE_SECONDS

    def _clear(self):
        if self._token:
            self._token = ''
            self._generation += 1
        self._deadline = self._wall_deadline = 0.

    def _expire(self):
        # macOS monotonic time may pause during sleep. A wall clock rollback
        # must not give a previously unlocked session extra time either.
        if self._token and (time.monotonic() >= self._deadline or time.time() >= self._wall_deadline):
            self._clear()

    @property
    def generation(self) -> int:
        with self._mutex:
            self._expire()
            return self._generation

    def active(self) -> bool:
        with self._mutex:
            self._expire()
            return bool(self._token)

    def valid(self, token: str, touch: bool = False) -> bool:
        with self._mutex:
            self._expire()
            if (not self._token or type(token) is not str or not _TOKEN.fullmatch(token)
                    or not hmac.compare_digest(self._token, token)):
                return False
            if touch:
                self._touch()
            return True

    def lock(self, token: str) -> bool:
        with self._mutex:
            if not self.valid(token):
                return False
            self._clear()
            return True

    def close(self):
        with self._mutex:
            self._clear()
