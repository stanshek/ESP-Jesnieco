"""Smoke-test only the dedicated service. Never display hostnames or credentials."""
from local_paths import PRIVATE
import argparse, hashlib, json, os, subprocess, urllib.request, urllib.error
from voice_server import device_key,PORT,STATE
def domain():
    return json.loads(subprocess.check_output(['tailscale','status','--json']))['Self']['DNSName'].rstrip('.')

def capture():
    active = json.loads(subprocess.check_output(['tailscale', 'serve', 'status', '--json']))
    if not isinstance(active, dict) or any(active.get('AllowFunnel', {}).values()):
        raise ValueError('Unexpected existing public entry')
    routes = {name: hashlib.sha256(json.dumps(cfg, sort_keys=True).encode()).hexdigest()
              for name, cfg in active.get('Web', {}).items()}
    PRIVATE.mkdir(parents=True, mode=0o700, exist_ok=True)
    if PRIVATE.is_symlink() or PRIVATE.stat().st_mode & 0o077:
        raise PermissionError('Private checks directory required')
    with os.fdopen(os.open(PRIVATE/'before-ts.json', os.O_CREAT|os.O_EXCL|os.O_WRONLY, 0o600), 'w') as f:
        json.dump(routes, f)
    print('Recorded local baseline. No routes changed.')

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None

def verify(funnel=False):
    wanted=json.loads((PRIVATE/'before-ts.json').read_text())
    active=json.loads(subprocess.check_output(['tailscale','serve','status','--json']))
    for route,h in wanted.items():
        assert h==hashlib.sha256(json.dumps(active['Web'][route],sort_keys=True).encode()).hexdigest()
    allowed={k for k,v in active.get('AllowFunnel',{}).items() if v}
    assert allowed==({domain()+':443'} if funnel else set()),'Unanticipated Funnel change'
    print('Existing routes unchanged. Public ports:',[x.split(':')[-1] for x in allowed])
def smoke(base):
    op=urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    def post(path,payload=b'',which='key',expected=200):
        h={'Content-Type':'application/octet-stream'}
        if which=='key':h['Authorization']='Bearer '+device_key()
        if which=='bad':h['Authorization']='Bearer '+'f'*64
        r=urllib.request.Request(base+path,data=payload,headers=h,method="POST")
        try:
            with op.open(r, timeout=95) as res:
                assert res.geturl()==base+path
                status=res.status; body=res.read()
        except urllib.error.HTTPError as e:
            status=e.code;body=b''
        assert status==expected,(path,status,expected)
        return body
    post('/voice',which='none',expected=401)
    post('/check',which='bad',expected=401)
    post('/admin',expected=404)
    post('/v1/chat/completions',expected=404)
    post('/owner',which='none',expected=404)
    post('/voice',expected=401)
    post('/action',b'poll',expected=401)
    post('/action',b'resume',expected=401)
    post('/pause',which='none',expected=401)
    post('/pause',expected=401)
    post('/usage',which='none',expected=401)
    post('/usage',expected=401)
    post('/vision',which='none',expected=401)
    post('/vision',expected=401)
    post('/analyze',which='none',expected=401)
    post('/analyze',expected=401)
    for route in ('/team','/center','/brief'):
        post(route,which='none',expected=401)
        post(route,expected=401)
    from pin_access import PinAccess
    status=PinAccess(STATE).status()
    body=post('/check',expected=403 if status==403 else 200)
    assert body=={403:b'',201:b'new',200:b'ok'}[status]
    print('PIN state',status,'phone route retired, device key alone cannot call voice, actions, usage, vision, team, center or brief')
if __name__=='__main__':
    parser = argparse.ArgumentParser(description='Run local checks without contacting Tailscale by default')
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument('--capture', action='store_true', help='Save a private baseline before enabling Funnel')
    modes.add_argument('--https', action='store_true', help='Verify existing routes and the paired HTTPS endpoint')
    opts = parser.parse_args()
    try:
        if opts.capture:
            capture()
        elif opts.https:
            verify(True)
            smoke('https://'+domain())
        else:
            smoke('http://127.0.0.1:'+str(PORT))
    except Exception as e:
        print('failed', type(e).__name__,e.args if isinstance(e,AssertionError) else '')
        raise SystemExit(1)
