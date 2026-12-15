import socket,sys,ipaddress,logging
import smoke
from local_paths import PRIVATE
ip=(PRIVATE/'public-ip').read_text().strip()
assert ipaddress.ip_address(ip).is_global
name=smoke.domain()
original=socket.getaddrinfo
def public(host,*args,**kwargs):
    return original(ip if host==name else host,*args,**kwargs)
socket.getaddrinfo=public
try:
    smoke.verify(True)
    smoke.smoke('https://'+name)
    print('TLS verified at public DNS address')
except Exception as e:
    print('failed',type(e).__name__,str(e).replace(name,'[host]')[:90])
    sys.exit(1)
