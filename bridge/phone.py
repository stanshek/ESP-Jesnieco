"""Trusted launcher on Bridge. Generate invitation only on this computer."""
import json
import os
from pathlib import Path
import subprocess
import sys
from owner_access import digest, domain, read_record, revoke, ticket, write_record

ROOT=Path(__file__).resolve().parents[1]
CACHE=Path.home()/'Library/Caches/ESP-Jesnieco-Build'
DIR=Path.home()/'Library/Application Support/Jesnieco Voice'

def show(remote_once=False):
    current=domain()
    if current!=(DIR/'owner-host').read_text().strip():
        raise RuntimeError
    src=ROOT/'scripts/PhonePair.swift'
    binary=CACHE/'PhonePair'
    CACHE.mkdir(parents=True,mode=0o700,exist_ok=True)
    if binary.is_symlink() or src.is_symlink():
        raise ValueError
    if not binary.is_file() or src.stat().st_mtime_ns>binary.stat().st_mtime_ns:
        subprocess.run(['/usr/bin/swiftc','-swift-version','6','-O',str(src),'-o',str(binary)],
                       capture_output=True,check=True,timeout=90)
    item=ticket(DIR)
    try:
        payload=('https://'+current+'/owner#ticket='+item+'\n'+digest(item)+'\n').encode('ascii')
        command=[str(binary)] + (['--remote-once'] if remote_once else [])
        subprocess.run(command,input=payload,capture_output=True,check=True,timeout=330)
    finally:
        if read_record(DIR,'owner-invite.json').get('hash')==digest(item):
            write_record(DIR,'owner-invite.json',{})

def main():
    os.umask(0o077)
    if DIR.is_symlink() or DIR.stat().st_mode & 0o077:
        raise ValueError
    if sys.argv[1:] in (['--pair'],['--pair','--remote-once']):
        show('--remote-once' in sys.argv)
        return
    if sys.argv[1:]:
        raise ValueError
    print('Hermes · 手机授权管理')
    print('手机配对状态　'+('已配对' if read_record(DIR,'owner-phone.json') else '尚未配对或已过期'))
    print('1 显示配对二维码　　2 立即锁定并撤销手机授权　　回车退出')
    entry=input('请选择 › ').strip()
    if entry=='1':
        print('请用本人的手机相机扫码。新手机配对成功后旧手机失效。')
        show()
    elif entry=='2':
        revoke(DIR)
        print('已撤销手机授权。已执行的操作无法通过锁定撤回。')

if __name__=='__main__':
    try:
        main()
    except (EOFError,KeyboardInterrupt):
        raise SystemExit(1)
    except Exception:
        print('无法发起配对。请确认本机服务、Tailscale 和开发工具可以使用。')
        raise SystemExit(1)
