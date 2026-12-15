"""Private loopback voice bridge. Local audio for the PIN-gated Hermes client."""
import atexit
import audioop  # Pinned Python 3.12 runtime, IMA ADPCM codec
import io
import logging
import os
from pathlib import Path
import re
import secrets
import wave

from aiohttp import ClientSession, ClientTimeout, FormData, web
from jesnieco_tts import Speech
from model_config import BASE, LOCAL_TOKEN, MODELS, local_url

STATE = Path.home() / 'Library/Application Support/Jesnieco Voice'
KEY_FILE = STATE / 'device.key'
ASR = MODELS['asr']
STT_URL = BASE + '/audio/transcriptions'
RATE = 16000
MAX_INPUT = RATE * 2 * 15
MAX_SPEECH = RATE * 2 * 25
PORT = 18734
ADPCM = 'audio/x-ima-adpcm'

def compress(pcm):
    if len(pcm) % 4 == 2:
        pcm += bytes(2)
    return audioop.lin2adpcm(pcm, 2, None)[0]


def provision():
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    if STATE.is_symlink() or STATE.stat().st_mode & 0o077:
        raise PermissionError('Check private directory permissions')
    if not KEY_FILE.exists():
        with KEY_FILE.open('x') as f:
            f.write(secrets.token_hex(32))
    device_key()

def device_key():
    if KEY_FILE.is_symlink() or KEY_FILE.stat().st_mode & 0o077:
        raise PermissionError('Check key permissions')
    key = KEY_FILE.read_text().strip()
    if not re.fullmatch('[0-9a-f]{64}', key):
        raise ValueError('Invalid key')
    return key

def to_wave(audio):
    buf = io.BytesIO()
    with wave.open(buf,'wb') as f:
        f.setparams((1,2,RATE,0,'NONE',''))
        f.writeframes(audio)
    return buf.getvalue()

async def transcribe(pcm):
    boundary = FormData()
    boundary.add_field('model',ASR)
    boundary.add_field('language','zh')
    boundary.add_field('file',to_wave(pcm),filename='input.wav',content_type='audio/wav')
    url = local_url(STT_URL, 'audio/transcriptions')
    hdr = {'Authorization':'Bearer ' + LOCAL_TOKEN.read_text()}
    async with ClientSession(trust_env=False,timeout=ClientTimeout(total=32)) as session:
        async with session.post(url,data=boundary,headers=hdr,allow_redirects=False) as response:
            if response.status != 200:
                raise RuntimeError('ASR unavailable')
            result = (await response.json()).get('text','').strip()
            if not result or len(result)>700:
                raise ValueError('Invalid transcript')
            return result

speak = Speech(STATE / 'jesnieco-tts', MAX_SPEECH)
atexit.register(speak.close)

def reply(status,body=b''):
    return web.Response(body=body,status=status,content_type='application/octet-stream',
                        headers={'Cache-Control':'no-store','X-Content-Type-Options':'nosniff'})

if __name__ == '__main__':
    logging.disable(logging.CRITICAL)
    from pin_server import start
    start()
