"""Run one personal Hermes turn per authenticated voice request."""
import json
import os
from pathlib import Path
import re
import select
import signal
import socket
import subprocess
import sys
import threading
import time

if __name__=='__main__':
    sys.path.insert(0,str(Path(__file__).resolve().parent))

from hermes_core import HISTORY_TURNS, _runtime, _speech
from model_config import LOCAL_TOKEN
from owner_access import PRIVATE_BLOB, HISTORY_IDLE, extraction_policy
import pdf_jobs

LIMIT=65536
BUDGET=78
REVOKED='授权已结束，本次不再返回个人内容。'
DENIED='这项操作未获批准。需要确认时，请打开手机授权页再试。'
BLOCKED_PAGE='这个链接可能含有凭证、指向内网或格式不支持，请换一个公开链接。'
FAILED='个人助手没能完成请求，请看手机授权页。'
TIMEOUT='处理超时，请在电脑上核对结果后再试。'


def send(channel,data):
    message=json.dumps(data,ensure_ascii=False,allow_nan=False).encode('utf-8')
    if len(message)>LIMIT:
        raise ValueError('Frame too large')
    channel.sendall(message+b'\n')


def read(stream):
    data=stream.readline(LIMIT+2)
    if len(data)>LIMIT+1 or not data.endswith(b'\n'):
        raise ValueError('Incomplete response')
    return json.loads(data)


def child(app,fd):
    from owner_agent import run_owner
    with socket.socket(fileno=fd) as channel, channel.makefile('rb') as stream:
        channel.set_inheritable(False)
        request=read(stream)
        serial=threading.Lock()
        stopped=threading.Event()
        def authorize(name,args,verified=()):
            with serial:
                if stopped.is_set():
                    return False
                try:
                    send(channel,{'kind':'tool','name':name,'args':args,'verified':verified})
                    if read(stream) is True:
                        return True
                except Exception:
                    pass
                stopped.set()
                return False
        def pdf_search(args):
            # Reached only after the exact approved arguments were consumed by
            # the Hermes registry. The server owns only the bounded file scan.
            with serial:
                if stopped.is_set():
                    raise PermissionError
                send(channel,{'kind':'pdf_search','args':args})
                result=read(stream)
                if type(result) is not dict or 'total_count' not in result:
                    raise PermissionError
                return json.dumps(result,ensure_ascii=False)
        try:
            result=run_owner(Path(app),request,authorize,pdf_search)
            if stopped.is_set():
                raise PermissionError
            send(channel,{'kind':'answer','reply':result['reply']})
        except PermissionError:
            send(channel,{'kind':'denied'})
        except Exception:
            send(channel,{'kind':'failure'})


def environment():
    home=Path.home()
    driver=Path('/Applications/CuaDriver.app/Contents/MacOS/cua-driver')
    env={'HOME':str(home),'USER':home.name,'LOGNAME':home.name,'LANG':'zh_CN.UTF-8',
         'PATH':str(home/'.local/bin')+':/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin',
         'HERMES_HOME':str(home/'.hermes'),'AGORA_HOME':str(home/'.agora'),
         'HERMES_DISABLE_LAZY_INSTALLS':'1','NO_PROXY':'127.0.0.1,localhost',
         'CUA_DRIVER_RS_TELEMETRY_ENABLED':'0'}
    if driver.is_file() and os.access(driver,os.X_OK):
        env['HERMES_CUA_DRIVER_CMD']=str(driver)
    for k in ('TMPDIR','__CF_USER_TEXT_ENCODING'):
        if k in os.environ:
            env[k]=os.environ[k]
    return env


def _safe_reply(text):
    reply=_speech(text)
    if not reply or PRIVATE_BLOB.search(reply):
        return '回答可能含有敏感信息，已停止播报。'
    return reply


def wait_for_reply(channel,proc,access,g,prompt,end,cancel):
    after_web=False
    approved_pdf=None
    with channel.makefile('rb') as stream:
        while True:
            if cancel.is_set() or not access.valid(g):
                return REVOKED
            if time.monotonic()>=end:
                return TIMEOUT
            if not select.select([channel],[],[],0.2)[0]:
                if proc.poll() is not None:
                    return FAILED
                continue
            data=read(stream)
            kind=data.get('kind')
            if kind=='answer':
                return _safe_reply(data['reply'])
            if kind=='denied':
                return DENIED
            if kind=='pdf_search':
                args=data.get('args')
                if (approved_pdf is None or after_web
                        or json.dumps(args,sort_keys=True,allow_nan=False)!=approved_pdf):
                    return DENIED
                approved_pdf=None
                result,spoken=pdf_jobs.lookup(access,g,args,end,cancel)
                if spoken:
                    return _safe_reply(spoken)
                if not access.valid(g) or cancel.is_set():
                    return REVOKED
                send(channel,result)
                continue
            if kind!='tool':
                return FAILED
            approved_pdf=None
            name=data.get('name')
            approved=access.authorize(g,prompt,name,data.get('args'),end-2,cancel,
                                      data.get('verified',[]),after_web)
            if name in ('web_search','web_extract'):
                after_web=True
            if (approved and not after_web and name=='search_files'
                    and pdf_jobs.requested(prompt,data.get('args'))):
                approved_pdf=json.dumps(data['args'],sort_keys=True,allow_nan=False)
            send(channel,bool(approved))
            if not approved:
                if name=='web_extract' and isinstance(data.get('args'),dict) and (
                        extraction_policy(prompt,data['args'],data.get('verified',[])) is False):
                    return BLOCKED_PAGE
                return DENIED


def invoke(access,g,question,history,end,cancel):
    app,python=_runtime()
    if not access.valid(g) or cancel.is_set():
        return REVOKED
    token=LOCAL_TOKEN.read_text()
    if not access.valid(g) or cancel.is_set():
        return REVOKED
    local,peer=socket.socketpair()
    with local,peer:
        local.settimeout(4)
        p=subprocess.Popen([str(python),'-I','-B',str(Path(__file__).resolve()),
                            '--personal',str(app),str(peer.fileno())],
                           stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                           pass_fds=(peer.fileno(),),cwd=Path.home(),env=environment(),start_new_session=True)
        peer.close()
        try:
            send(local,{'auth':token,'question':question,'history':history})
            result=wait_for_reply(local,p,access,g,question,end,cancel)
            if token in result:
                return '已阻止敏感内容播报。'
            return result
        finally:
            try:
                p.wait(timeout=0.4)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(p.pid,signal.SIGTERM)
                    p.wait(timeout=0.8)
                except subprocess.TimeoutExpired:
                    os.killpg(p.pid,signal.SIGKILL)
                    p.wait(timeout=2)
                except ProcessLookupError:
                    pass


def ask(access,g,question,cancel,deadline=float('inf')):
    if not question.strip() or len(question)>512:
        return '请把问题说短一点。'
    with access.cv:
        if not access.valid(g) or access.busy:
            return REVOKED
        end=min(access.until,time.monotonic()+BUDGET,deadline)
        if end<=time.monotonic()+2:
            access.outcome=TIMEOUT
            return TIMEOUT
        access.busy=True
        access.outcome='正在处理'
        history=list(access.history)
    answer=FAILED
    try:
        with access.cv:
            if not access.valid(g) or cancel.is_set():
                return REVOKED
            followup=pdf_jobs.followup(access,question)
        if followup:
            answer=_safe_reply(followup)
        else:
            answer=invoke(access,g,question,history,end,cancel)
    except Exception:
        answer=FAILED
    finally:
        with access.cv:
            access.busy=False
            access.pending=None
            if not access.valid(g) or cancel.is_set():
                answer=REVOKED
            elif answer in (DENIED,FAILED,TIMEOUT,BLOCKED_PAGE):
                access.outcome=answer
            else:
                access.outcome='本轮已返回'
                access.history.extend([{'role':'user','content':question},
                                       {'role':'assistant','content':answer}])
                access.history=access.history[-2*HISTORY_TURNS:]
                access.history_until=time.monotonic()+HISTORY_IDLE
            access.cv.notify_all()
    return answer


if __name__=='__main__':
    if len(sys.argv)!=4 or sys.argv[1]!='--personal':
        raise SystemExit(2)
    child(sys.argv[2],int(sys.argv[3]))
