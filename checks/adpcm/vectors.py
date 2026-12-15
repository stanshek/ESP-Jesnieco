"""Pipe a deterministic reference corpus to check.c using Python 3.12."""
from array import array
import audioop, math, random, struct, sys

assert sys.byteorder == 'little'
out = sys.stdout.buffer
rng = random.Random(20261213)
phase = 2 * math.pi / 16000

def write(raw, encoded):
    restored = audioop.adpcm2lin(encoded, 2, None)[0]
    out.write(struct.pack('<II', len(raw)//2 if raw is not None else 0xffffffff, len(encoded)))
    if raw is not None:
        out.write(raw)
    out.write(encoded)
    out.write(restored)
    return restored

def check(raw):
    assert not len(raw) % 2
    padded = raw + (b'\0\0' if len(raw) % 4 else b'')
    encoded = audioop.lin2adpcm(padded, 2, None)[0]
    return encoded, write(raw, encoded)

def pcm(samples):
    return array('h', samples).tobytes()

assert check(pcm([0,1,-1,127,-128,32767,-32768,0])) == (
    bytes.fromhex('01 97 f7 f2'), pcm([0,1,0,11,-19,44,-92,5]))
for value, encoded in [(1,0x19), (-1,0x91), (0,0), (32767,0x7a), (-32768,0xf2)]:
    assert check(pcm([value]))[0] == bytes([encoded])
check(b'')
write(None,b'')
for x in range(-32768,32768):
    check(struct.pack('<h', x))
    write(None,struct.pack('<h', x))
for x in range(256):
    write(None,bytes([x]))
write(None,bytes(range(256)))
for x in [range(-32768,32768), range(32767,-32769,-1),
          [0]*16001, [32767]*16000, [-32768]*16000,
          [32767,-32768]*32768, [-32768,32767]*32767+[0],
          (int(25000*math.sin(phase*440*i)) for i in range(16000)),
          (int(8000*math.sin(phase*133*i)+3000*math.sin(phase*2700*i))
           for i in range(16001))]:
    check(pcm(x))
for n in [*range(512), 1023,1024,1025,15999,16000,16001,65535,65536,65537,
          399999,400000,400001, *[rng.randrange(1,4097) for _ in range(1024)]]:
    check(rng.randbytes(2*n))
    write(None,rng.randbytes((n+1)//2))
out.write(struct.pack('<II', 0xffffffff, 0xffffffff))
