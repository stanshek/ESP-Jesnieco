"""Offline Qwen3-TTS Base worker for Jesnieco's locally configured voice."""
import hashlib
import io
import json
import os
from pathlib import Path
import socket
import struct
import sys
import wave


def reference_files(root):
    """Reject broken, oversized or non-private input before attempting inference."""
    for name, limit in (('reference.wav', 8 << 20), ('reference.txt', 4096)):
        file = root / name
        if file.is_symlink() or not file.is_file():
            raise ValueError('Missing or invalid reference file')
        info = file.stat()
        if info.st_uid != os.getuid() or info.st_mode & 0o077 or info.st_nlink != 1:
            raise PermissionError('Private reference files required')
        if not 0 < info.st_size <= limit:
            raise ValueError('Invalid reference size')
    wav = root / 'reference.wav'
    audio = wav.read_bytes()
    text = (root / 'reference.txt').read_bytes()
    words = text.decode('utf-8-sig').strip()
    if not words or not any(ch.isalnum() for ch in words) or '\x00' in words:
        raise ValueError('Supply the corresponding UTF-8 transcript')
    try:
        with wave.open(io.BytesIO(audio), 'rb') as sample:
            fmt = sample.getnchannels(), sample.getsampwidth(), sample.getframerate()
            frames = sample.getnframes()
            if fmt != (1, 2, 24000) or not frames or frames > len(audio) // 2:
                raise ValueError('Expected 24 kHz mono signed 16-bit PCM WAV')
            if len(sample.readframes(frames)) != frames * 2:
                raise ValueError('Truncated reference WAV')
    except (EOFError, wave.Error, struct.error) as exc:
        raise ValueError('Invalid reference WAV') from exc
    return wav, words, {'reference.wav': hashlib.sha256(audio).hexdigest(),
                        'reference.txt': hashlib.sha256(text).hexdigest()}


def verified_reference(root):
    manifest = root / 'manifest.json'
    if manifest.is_symlink() or not manifest.is_file() or manifest.stat().st_size > 4 << 20:
        raise ValueError('Invalid voice manifest')
    info = manifest.stat()
    if info.st_uid != os.getuid() or info.st_mode & 0o077 or info.st_nlink != 1:
        raise PermissionError('Private voice manifest required')
    data = json.loads(manifest.read_bytes())
    actual = data.get('sha256') if isinstance(data, dict) else None
    wav, words, expected = reference_files(root)
    if not isinstance(actual, dict) or any(actual.get(k) != v for k, v in expected.items()):
        raise ValueError('Voice reference integrity check failed')
    return wav, words


def offline(event, args):
    if event in ('socket.connect', 'socket.getaddrinfo'):
        raise RuntimeError('Speech synthesis is offline')


def synthesizer():
    import mlx.core as mx
    from mlx_audio.tts.utils import load_model
    import numpy as np
    from scipy.signal import resample_poly

    reference, transcript = verified_reference(Path.cwd())
    model = load_model(str(Path('model').resolve()))
    if model.sample_rate != 24000:
        raise ValueError('Unexpected speech sample rate')

    def synthesize(text):
        mx.random.seed(121)
        chunks = model.generate(text=text, language='Chinese', ref_audio=str(reference),
                                ref_text=transcript, temperature=0.7, max_tokens=340, verbose=False)
        audio = np.concatenate([np.array(c.audio, dtype='float32').reshape(-1) for c in chunks])
        if not np.isfinite(audio).all() or audio.size < 2400:
            return b''
        pcm = resample_poly(audio.astype('float64'), 2, 3)
        peak = float(np.max(np.abs(pcm)))
        if peak < 0.02:
            return b''
        active = np.flatnonzero(np.abs(pcm) > peak * 0.012)
        pcm = pcm[max(0, active[0]-1600):active[-1]+3200]
        # No partial words. A pathological generation leaves the entire text visible.
        if len(pcm) > 16000 * 25:
            return b''
        voiced = pcm[np.abs(pcm) > 0.012]
        rms = np.mean(voiced**2)**0.5
        pcm *= min(0.16 / rms, 0.89 / peak)
        return (pcm * 32767).astype('<i2').tobytes()
    return synthesize


def serve(channel, synthesize):
    with channel.makefile('rb') as stream:
        while True:
            header = stream.read(4)
            if len(header) != 4:
                return
            size, = struct.unpack('!I', header)
            if not 0 < size <= 82 * 4:
                return
            payload = stream.read(size)
            if len(payload) != size:
                return
            text = payload.decode('utf-8')
            if len(text) > 82:
                return
            pcm = synthesize(text)
            channel.sendall(struct.pack('!I', len(pcm)) + pcm)
            del payload, text, pcm


if __name__ == '__main__':
    # FD 0 is a private, full-duplex socketpair, inherited only from this bridge.
    sys.addaudithook(offline)
    with socket.socket(fileno=0) as channel:
        serve(channel, synthesizer())
