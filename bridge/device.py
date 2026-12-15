"""Local maintenance via official mosaico.py, fixed target and USB transport only."""
import json,sys,os,base64,io,contextlib,subprocess,runpy,re
os.umask(0o077)
from local_paths import PRIVATE as Q, WORKSPACE as WS
if not (WS/'mosaico.py').is_file():
    raise SystemExit('请先运行 bash scripts/build.sh 准备本地工作目录')
os.chdir(WS)
expected=json.loads((Q/'original.json').read_text())
target=expected['device_id']
common=['--project','projects/jesnieco','--device-id',target,'--json']
def request(*args):
    result=subprocess.run([sys.executable,'mosaico.py','iris',*args,*common],capture_output=True,timeout=70)
    if result.returncode:
        print('Iris request failed',args[0],result.returncode)
        raise SystemExit(1)
    d=json.loads(result.stdout)
    assert d['ok'] and d['device_id']==target
    return d

def check():
    d=request('device-status')
    dev=d['device']
    assert not dev['stale'] and dev['board_id']=='esp-mosaico'
    assert dev['firmware_mode']=='normal'
    assert 'usb' in str(dev['transport']).lower() or dev['endpoint'].startswith('usb:')
    print('App:',dev['project_name'],dev['app_version'],'health:',dev['lifecycle_state'],'crashes:',dev['crash_count'],'updated boot:',d['boot_id']!=expected['boot_id'])
    assert dev['project_name'] in ('jesnieco', 'Jesnieco') and d['boot_id']!=expected['boot_id']
    return d
def pair():
    from pathlib import Path
    token=(Path.home()/'Library/Application Support/Jesnieco Voice/device.key').read_text().strip()
    hostname=json.loads(subprocess.check_output(['/opt/homebrew/bin/tailscale','status','--json']))['Self']['DNSName'].rstrip('.')
    assert re.fullmatch('[0-9a-f]{64}',token) and hostname.endswith('.ts.net')
    # In-memory argument only. CLI forwards the binary payload through stdin.
    args=sys.argv
    dest=io.StringIO()
    try:
        sys.argv=['mosaico.py','iris','rpc','0x4e59','1',*common,'--payload-hex',(token+hostname).encode('ascii').hex()]
        with contextlib.redirect_stdout(dest),contextlib.redirect_stderr(io.StringIO()):
            try:
                runpy.run_path('mosaico.py',run_name='__main__')
            except SystemExit as exitcode:
                if exitcode.code not in (None,0): raise RuntimeError('Could not enroll')
    finally:
        sys.argv=args
    return json.loads(dest.getvalue())

def state(d):
    assert d['ok'] and d['device_id']==target
    answer=json.loads(base64.b64decode(d['response']['payload_base64']))
    print({k:answer[k] for k in ('view','wifi','err','sent','played','attempts')})
    return answer
if __name__=='__main__':
    action=sys.argv[1]
    idn=check()
    if action=='identify':
        (Q/'current-device.json').write_text(json.dumps(idn))
    elif action=='pair':
        state(pair())
    elif action in ('state','test'):
        state(request('rpc','0x4e59','3' if action=='test' else '2'))
    elif action=='shot':
        name=sys.argv[2]
        assert re.fullmatch('[a-z0-9-]+',name)
        file=Q/(name+'.png')
        response=request('screenshot',str(file))
        (Q/(name+'.json')).write_text(json.dumps(response))
        print('saved',file.name)
