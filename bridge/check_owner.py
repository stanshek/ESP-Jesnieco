"""Production HTTPS checks. Never pair or unlock an actual client."""
import http.client
import ipaddress
import json
import socket
import ssl

from local_paths import PRIVATE
from owner_access import domain


def verify():
    ip=(PRIVATE/'public-ip').read_text().strip()
    assert ipaddress.ip_address(ip).is_global
    host=domain()
    headers={'Content-Type':'application/json','Origin':'https://'+host,'X-Hermes-Owner':'1'}
    with socket.create_connection((ip,443),timeout=15) as tcp:
        with ssl.create_default_context().wrap_socket(tcp,server_hostname=host) as tls:
            client=http.client.HTTPSConnection(host,timeout=15)
            client.sock=tls
            for action in ('','state','resume','lock','approve'):
                if action:
                    client.request('POST','/owner',json.dumps({'action':action}),headers)
                else:
                    client.request('GET','/owner')
                response=client.getresponse()
                data=response.read()
                print('owner',action or 'GET',response.status,flush=True)
                assert response.status==(401 if action else 200)
                assert response.getheader('Cache-Control')=='no-store'
                assert not response.getheader('Set-Cookie')
                if not action:
                    assert b'__NONCE__' not in data and b'/owner' in data
                    assert "frame-ancestors 'none'" in response.getheader('Content-Security-Policy')
                if response.will_close:
                    raise RuntimeError('Test transport closed')


if __name__=='__main__':
    try:
        verify()
    except Exception as err:
        print(type(err).__name__)
        raise SystemExit(1)
