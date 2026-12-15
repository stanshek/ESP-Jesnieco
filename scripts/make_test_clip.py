"""Generate a 1 s two-note PCM fixture with no recorded audio or voice."""
from math import pi, sin
from pathlib import Path
from struct import pack

def clip():
    for i in range(16000):
        t = (i % 8000) / 16000
        amp = min(1.0, t * 50, (0.5-t) * 50)
        yield int(9000 * amp * sin(2*pi*(440 if i<8000 else 660)*t))

if __name__ == '__main__':
    target = Path(__file__).resolve().parents[1]/'firmware/components/app_assistant/selftest.pcm'
    target.write_bytes(pack('<16000h', *clip()))
