import concurrent.futures,socket,ssl,subprocess,json,time,ipaddress,sys
from local_paths import PRIVATE
from smoke import domain,verify
def addresses(d, *, public=False):
    s = json.loads(subprocess.check_output(['tailscale','status','--json']))
    ip=s['Self']['TailscaleIPs'][0]
    yield 'tailnet',ip
    if not public:
        return
    for server in ['1.1.1.1','8.8.8.8','223.5.5.5']:
        ips=subprocess.run(['dig','@'+server,d,'A','+short','+time=3','+tries=1'],text=True,capture_output=True).stdout
        for line in ips.strip().splitlines():
            try:
                if ipaddress.ip_address(line).is_global:yield server, line
            except ValueError:pass
    for srv in ['https://dns.google/resolve','https://cloudflare-dns.com/dns-query']:
        try:
            j=json.loads(subprocess.check_output(['curl','-fsS','--max-time','7','-H','accept: application/dns-json',srv+'?name='+d+'&type=A'],stderr=subprocess.DEVNULL))
            print('public DNS lookup',srv.split('/')[2],j['Status'],len(j.get('Answer',[])))
            for record in j.get('Answer',[]):
                if record['type']==1 and ipaddress.ip_address(record['data']).is_global:yield 'doh',record['data']
        except Exception as e:print(type(e).__name__)
def probe(ip):
    d=domain()
    try:
        with socket.create_connection((ip,443),timeout=7) as s:
            with ssl.create_default_context().wrap_socket(s,server_hostname=d) as t:
                t.sendall(('POST /check HTTP/1.1\r\nHost: '+d+'\r\nContent-Length: 0\r\nConnection: close\r\n\r\n').encode())
                return (t.version(),t.recv(200).split(b'\r\n')[0].decode()[:40])
    except Exception as e:
        return (type(e).__name__,str(e).replace(d,'[domain]')[:82])
if __name__=='__main__':
    import argparse
    parser=argparse.ArgumentParser(description="Test the local Tailscale HTTPS route.")
    parser.add_argument('--public-dns', action='store_true',
                        help='Disclose the paired hostname to external public DNS resolvers and probe their answers')
    opts=parser.parse_args()
    d=domain();seen=set()
    with concurrent.futures.ThreadPoolExecutor(6) as ex:
        jobs={}
        for via,ip in addresses(d,public=opts.public_dns):
            if ip not in seen:
                seen.add(ip);jobs[ex.submit(probe,ip)]=(via,ip)
        for job in concurrent.futures.as_completed(jobs):
            via,ip=jobs[job];result=job.result();print(via,result)
            if via!='tailnet' and '401' in result[1]:
                (PRIVATE/'public-ip').write_text(ip)
