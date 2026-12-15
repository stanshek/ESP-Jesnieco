"""One local, serialized MLX worker. Speech never goes on a command line or disk."""
from pathlib import Path
import re
import socket
import struct
import subprocess
import threading
import time


def _read(sock, size, deadline):
    data = bytearray()
    while len(data) < size:
        left = deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError
        sock.settimeout(left)
        chunk = sock.recv(size - len(data))
        if not chunk:
            raise ConnectionError
        data.extend(chunk)
    return bytes(data)


class Speech:
    def __init__(self, root, limit, timeout=32):
        self.root = root
        self.limit = limit
        self.timeout = timeout
        self.lock = threading.Lock()
        self.proc = self.sock = None

    def _start(self):
        if self.proc and self.proc.poll() is None:
            return
        self._stop()
        parent, child = socket.socketpair()
        try:
            self.proc = subprocess.Popen(
                [str(self.root / 'env/bin/python'), '-I', '-B',
                 str(Path(__file__).resolve().with_name('tts_worker.py'))],
                cwd=self.root, stdin=child, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, close_fds=True,
                env={'HOME': str(Path.home()), 'LANG': 'zh_CN.UTF-8',
                     'PATH': '/usr/bin:/bin', 'HF_HUB_OFFLINE': '1',
                     'TRANSFORMERS_OFFLINE': '1', 'HF_HUB_DISABLE_TELEMETRY': '1',
                     'HF_HUB_DISABLE_IMPLICIT_TOKEN': '1', 'TOKENIZERS_PARALLELISM': 'false'})
            self.sock = parent
        except Exception:
            parent.close()
            raise
        finally:
            child.close()

    def _stop(self):
        if self.sock is not None:
            self.sock.close()
            self.sock = None
        if self.proc is not None:
            if self.proc.poll() is None:
                self.proc.kill()
            self.proc.wait()
            self.proc = None

    def close(self):
        with self.lock:
            self._stop()

    def warm(self):
        # Loading runs in the child, never on the bridge event loop.
        with self.lock:
            try:
                self._start()
            except OSError:
                pass  # Keep PIN, dashboards and text answers available.

    def __call__(self, text):
        text = re.sub(r'\[\[.*?\]\]|[\x00-\x1f\[\]*#\x60]', ' ', text).strip()
        if not text or len(text) > 82 or not any(c.isalnum() for c in text):
            return b''
        payload = text.encode('utf-8')
        with self.lock:
            try:
                self._start()
                deadline = time.monotonic() + self.timeout
                self.sock.settimeout(self.timeout)
                self.sock.sendall(struct.pack('!I', len(payload)) + payload)
                size, = struct.unpack('!I', _read(self.sock, 4, deadline))
                if size % 2 or size > self.limit:
                    raise ValueError('Invalid speech frame')
                return _read(self.sock, size, deadline)
            except (OSError, ValueError):
                # Never let a late frame become a different session's audio.
                self._stop()
                return b''
