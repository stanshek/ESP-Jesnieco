"""Timing on the authorized HTTPS voice endpoint with a fixed test clip."""
import ssl, socket, ipaddress, smoke, time, http.client, struct, sys
from local_paths import PRIVATE
from voice_server import compress,ADPCM,device_key,audioop
from test_voice import check_result,test_audio
def measure():
    ip=(PRIVATE/'public-ip').read_text().strip()
    assert ipaddress.ip_address(ip).is_global
    host=smoke.domain()
    original=socket.getaddrinfo
    socket.getaddrinfo=lambda h,*a,**kw:original(ip if h==host else h,*a,**kw)
    audio=compress(test_audio())
    a=time.monotonic()
    c=http.client.HTTPSConnection(host,timeout=70)
    c.connect()
    b=time.monotonic()
    c.request("POST","/voice",body=audio,headers={'Content-Type':ADPCM,'Authorization':'Bearer '+device_key()})
    r=c.getresponse()
    assert r.status==200
    d=time.monotonic()
    x=r.read(); c.close()
    e=time.monotonic()
    offset=struct.unpack('<I',x[:4])[0]+4
    check_result(x[:offset]+audioop.adpcm2lin(x[offset:],2,None)[0])
    print('sent bytes',len(audio),'received bytes',len(x),'TLS, request, download, all (s)',*[round(t,1) for t in (b-a,d-b,e-d,e-a)])
if __name__=='__main__':
    try: measure()
    except Exception as e:
        print(type(e).__name__)
        sys.exit(1)
