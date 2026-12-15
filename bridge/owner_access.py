"""Persistent daily access for a paired device, with single-use tool decisions."""
import asyncio
import collections
from contextlib import contextmanager
import fcntl
import hashlib
import hmac
import json
import math
import os
from pathlib import Path
import re
import secrets
import subprocess
import threading
import time
import unicodedata
from urllib.parse import unquote, urlsplit

from aiohttp import web

import skill_reader
import system_status

SESSION = 30 * 86400
HISTORY_IDLE = 300
APPROVAL = 45
COOKIE = '__Secure-hermes-owner'
ALLOWED_READS = frozenset({
    'skills_list', 'session_search',
    'mcp__agora__memory_read', 'mcp__agora__memory_search',
    'mcp__agora__kb_list', 'mcp__agora__kb_search',
})
SENSITIVE = re.compile(r'(?i)(?:^|[\\/])(?:\.env(?:\..*)?|\.ssh|\.aws|\.gnupg|\.omlx|\.hermes|'
                       r'\.codex|\.config|keychains|jesnieco voice|[^/]*\.(?:pem|key|p12)|'
                       r'[^/]*(?:password|credential|secret|token)[^/]*)(?:[/\\]|$)')
PRIVATE_BLOB = re.compile(r'(?i)(?:bearer\s+\S+|(?:sk|ghp|xoxb)[-_][\w-]{12,}|[a-f0-9]{48,}|'
                          r'-----BEGIN [A-Z ]*PRIVATE KEY|[\w.-]+\.ts\.net\b)')


# Only release short search terms grounded in this turn's speech. The model
# also sees personal memory, previous turns and tool results. None of those
# may contribute new terms to an automatic outbound search.
SEARCH_PRIVATE=re.compile(
    r'(?i)(?:密码|口令|验证码|身份证|银行卡|密钥|住址|手机号|病历|'
    r'password|passwd|bearer|secret|api[\s_-]*key|access[\s_-]*token|'
    r'(?:\d[ .-]*){7}|[a-z0-9_-]{28,}|localhost|'
    r'(?:[a-z0-9-]+\.)+[a-z]{2,}|(?:\d{1,3}\.){3}\d{1,3})')


def is_daily_search(question,args):
    query=args.get('query')
    limit=args.get('limit',5)
    if (set(args)-{'query','limit'} or type(query) is not str or not 1<=len(query)<=120
            or type(limit) is not int or not 1<=limit<=10):
        return False
    if any(not ch.isprintable() and ch!='\u3000' for ch in query):
        return False
    q=unicodedata.normalize('NFKC',query).casefold()
    if (not re.fullmatch(r"""[a-z0-9\u3400-\u9fff +.,!?'“”"。、《》()_-]+""",q)
            or SEARCH_PRIVATE.search(q) or SEARCH_PRIVATE.search(re.sub(r'[\s_-]','',q))):
        return False
    # Allow punctuation/spacing differences and reordering of words a speaker
    # actually said. Never use a model-generated summary as the source.
    spoken=unicodedata.normalize('NFKC',question).casefold()
    source=''.join(re.findall(r'[a-z0-9\u3400-\u9fff]+',spoken))
    words=re.findall(r'[a-z0-9]+|[\u3400-\u9fff]+',q)
    return bool(words) and all(w in source or w in source.replace('的','') for w in words)


# Decide before doing any DNS lookup or forwarding a URL to the extractor.
# The worker additionally enforces Hermes DNS checks and a Tavily-only client.
PUBLIC_HOST=re.compile(r'(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}')
LOCAL_SUFFIXES=('localhost','local','localdomain','internal','intranet','corp','home',
                'lan','arpa','onion','test','invalid','example','ts.net','localtest.me')
LINK_SECRET=re.compile(
    r'(?i)(?:^|[/?&=._~-])(?:pass(?:word|wd)?|auth(?:entication|orization)?|oauth\d*|'
    r'api[_-]?key|access[_-]?key|(?:id|access|refresh)?[_-]?token|session(?:id)?|'
    r'signature|sig|secret|otp|ticket|sso|reset|invite|login|logout|unsubscribe|'
    r'confirm|redeem|delete|activate|callback|private|checkout|支付|验证码|密钥)(?:$|[/?&=._~-])')
COMMON_QUERY=re.compile(
    r'(?i)(?:(?:p|page|pageno|page_num|offset|start|(?:news|article|post|item|content|doc|cat|c|a)?_?id)'
    r'=[0-9]{1,16}|(?:v|lang|locale)=[a-z0-9_-]{1,12})')


def page_policy(question,url,verified):
    """False blocks a sensitive target, None asks, True permits public reading."""
    if (type(url) is not str or not 1<=len(url)<=1024 or not url.isprintable()
            or re.search(r'[\s\\@#]|%(?![0-9a-fA-F]{2})',url)):
        return False
    try:
        parts=urlsplit(url)
        host=parts.hostname or ''
        if (parts.scheme not in ('https','http') or len(host)>253
                or parts.netloc.lower()!=host or not PUBLIC_HOST.fullmatch(host)
                or any(host==s or host.endswith('.'+s) for s in LOCAL_SUFFIXES)):
            return False
        path=unquote(parts.path,errors='strict')
        query=unquote(parts.query,errors='strict')
    except (ValueError,UnicodeError):
        return False
    if (not (path+query).isprintable() or re.search(r'[\\@#%?]',path+query)
            or any(p in ('.','..') for p in path.split('/'))
            or LINK_SECRET.search(path+'?'+query) or PRIVATE_BLOB.search(path+query)):
        return False
    if (host in {'bit.ly','t.co','tinyurl.com','goo.gl','is.gd','aka.ms'}
            or not re.fullmatch(r'[/\w.,~() -]*',path)
            or re.search(r'[a-zA-Z0-9_]{32,}',path)
            or (query and not all(COMMON_QUERY.fullmatch(t) for t in query.split('&')))):
        return None
    # Raw tool arguments cannot assert provenance. Evidence travels separately
    # from the dispatch wrapper and is valid only in this one worker process.
    if isinstance(verified,(list,tuple)) and url in verified:
        return True
    named=re.escape(host)+(r'/?' if parts.path in ('','/') else re.escape(parts.path))
    if parts.query:
        named+=re.escape('?'+parts.query)
    prefix=r'(?<![A-Za-z0-9@./_-])(?:'+parts.scheme+r'://)?'
    if re.search(prefix+named+r'(?![a-zA-Z0-9_./?&%#@:-])',question,re.IGNORECASE|re.ASCII):
        return True
    return None


def extraction_policy(question,args,verified):
    urls=args.get('urls')
    limit=args.get('char_limit',10000)
    if (set(args)-{'urls','char_limit'} or type(urls) is not list or not 1<=len(urls)<=5
            or type(limit) is not int or not 2000<=limit<=30000):
        return False
    decisions=[page_policy(question,url,verified) for url in urls]
    if False in decisions:
        return False
    if len(urls)<=2 and limit<=15000 and all(decisions):
        return True
    return None


def is_local_read(name,args):
    if args.get('cross_profile') or (name=='session_search' and
            (args.get('profile') or '/' in str(args.get('session_id','')))):
        return False
    if name=='system_status':
        return system_status.is_status(args)
    if name=='terminal':
        return bool(system_status.fixed_command(args))
    if name=='skill_view':
        return skill_reader.is_skill_request(args)
    if name=='search_files' and args.get('target','content')!='files':
        import content_search
        return content_search.can_search(args)
    if name=='computer_use':
        return args=={'action':'list_apps'}
    if name in ALLOWED_READS:
        return True
    if name not in ('read_file','search_files'):
        return False
    raw = args.get('path')
    if not isinstance(raw,str) or not raw or raw.startswith(('//','file:')) or '://' in raw:
        return False
    try:
        path = Path(raw).expanduser()
        if not path.is_absolute() or SENSITIVE.search(raw):
            return False
        path = path.resolve(strict=True)
        if SENSITIVE.search(str(path)) or not any(path.is_relative_to(p) for p in (
                Path.home()/'Documents', Path.home()/'Desktop', Path.home()/'Downloads')):
            return False
        if name=='search_files':
            return args.get('target')=='files' and not args.get('follow') and not args.get('follow_symlinks')
        return path.is_dir() or (path.is_file() and path.suffix.lower() in (
            '.md','.txt','.csv','.py','.c','.h','.ts','.rst'))
    except (ValueError, OSError, RuntimeError):
        return False


def digest(value):
    return hashlib.sha256(value.encode('ascii')).hexdigest()


def domain():
    result = subprocess.run(['/opt/homebrew/bin/tailscale','status','--json'],
                            capture_output=True, timeout=6, check=True)
    value = json.loads(result.stdout)['Self']['DNSName'].rstrip('.').lower()
    if not re.fullmatch(r'[a-z0-9.-]+\.ts\.net',value):
        raise ValueError('Missing local Funnel address')
    return value


def write_record(directory,name,data):
    path = directory / name
    tmp = directory / ('.stage-' + secrets.token_hex(12))
    with open(os.open(tmp,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600),'w') as f:
        json.dump(data,f)
    os.replace(tmp,path)


def read_record(directory,name):
    f=directory/name
    try:
        if f.is_symlink() or f.stat().st_mode & 0o077:
            return {}
        data=json.loads(f.read_bytes())
        if type(data) is dict and type(data.get('until')) in (int,float) and data['until']>time.time():
            return data
    except (OSError,ValueError,TypeError):
        pass
    return {}


@contextmanager
def control_lock(directory):
    # The Mac's revoke command and the service may change the pairing concurrently.
    fd=os.open(directory/'.owner-control.lock', os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
    try:
        fcntl.flock(fd,fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def phone(directory):
    record=read_record(directory,'owner-phone.json')
    value=record.get('hash')
    if (not isinstance(value,str) or not re.fullmatch('[0-9a-f]{64}',value)
            or type(record.get('paused',False)) is not bool
            or not 0<record['until']-time.time()<=SESSION+5):
        return {}
    return record


def ticket(directory):
    secret=secrets.token_hex(32)
    with control_lock(directory):
        write_record(directory,'owner-invite.json',{'hash':digest(secret),'until':time.time()+300})
    return secret


def revoke(directory):
    with control_lock(directory):
        write_record(directory,'owner-invite.json',{})
        write_record(directory,'owner-phone.json',{})


class Access:
    def __init__(self,directory,host,html):
        self.directory=directory
        self.host=host
        self.html=html
        self.cv=threading.Condition()
        self.epoch=0
        self.until=0.
        self.holder=None
        self.pending=None
        self.busy=False
        self.outcome=''
        self.history=[]
        self.history_until=0.
        self.pdf_job=None
        self.probes=collections.deque()
        with self.cv:
            self._restore(phone(self.directory))

    def _restore(self,record):
        # Existing paired phones predate the optional pause flag. Never renew their cookie.
        self._end()
        if record and not record.get('paused',False):
            self.holder=record['hash']
            self.until=time.monotonic()+max(0,record['until']-time.time())

    def _end(self):
        self.epoch+=1
        if self.pdf_job is not None:
            self.pdf_job.stop()
            self.pdf_job=None
        self.holder=None
        self.until=0.
        self.pending=None
        self.outcome=''
        self.history.clear()
        self.history_until=0.
        self.cv.notify_all()

    def _active(self):
        now=time.monotonic()
        if self.pdf_job is not None and now>=self.pdf_job.expires:
            self.pdf_job.stop()
            self.pdf_job=None
        if self.history and now>=self.history_until:
            self.history.clear()
            self.history_until=0.
        if self.holder is not None:
            current=phone(self.directory)
            if now>=self.until or current.get('hash')!=self.holder or current.get('paused'):
                self._end()
        return self.epoch if self.holder else None

    def grant(self):
        with self.cv:
            return self._active()

    def valid(self,g):
        with self.cv:
            return g is not None and self._active()==g

    def pair(self,t):
        with self.cv,control_lock(self.directory):
            record=read_record(self.directory,'owner-invite.json')
            if not isinstance(t,str) or not re.fullmatch('[0-9a-f]{64}',t) or not hmac.compare_digest(
                    record.get('hash',''),digest(t)):
                return None
            write_record(self.directory,'owner-invite.json',{})
            token=secrets.token_hex(32)
            current={'hash':digest(token),'until':time.time()+SESSION,'paused':False}
            write_record(self.directory,'owner-phone.json',current)
            self._restore(current)
            return token

    def command(self,cookie,action,ident=None):
        with self.cv:
            if not isinstance(cookie,str) or not re.fullmatch('[0-9a-f]{64}',cookie):
                return None
            holder=digest(cookie)
            if not hmac.compare_digest(phone(self.directory).get('hash',''),holder):
                return None
            now=time.monotonic()
            active=self._active()
            if action in ('lock','resume'):
                with control_lock(self.directory):
                    record=phone(self.directory)
                    if not hmac.compare_digest(record.get('hash',''),holder):
                        return None
                    if action=='resume' and (not record.get('paused') or self.busy):
                        raise ValueError('Already active or stopping')
                    record['paused']=action=='lock'
                    write_record(self.directory,'owner-phone.json',record)
                    self._restore(record)
            elif action in ('approve','deny'):
                p=self.pending
                if (active is None or not p or p.get('decision') is not None or now>=p['end']
                        or not isinstance(ident,str) or ident!=p['id']):
                    raise ValueError('Stale operation')
                p['decision']=action=='approve'
                self.pending=None
                self.cv.notify_all()
            elif action!='state':
                raise ValueError('Unknown operation')
            pending=None
            if self.pending and self.pending['end']>now:
                pending={k:self.pending[k] for k in ('id','question','name','arguments')}
                pending['seconds']=math.ceil(self.pending['end']-now)
            return dict(mode='daily-v1',unlocked=bool(self.holder),seconds=max(0,math.ceil(self.until-now)),
                        pending=pending,busy=self.busy,outcome=self.outcome)

    def authorize(self,g,question,name,args,deadline,cancelled,verified=(),after_web=False):
        if type(name)!=str or not re.fullmatch('[a-zA-Z0-9_.:-]{1,120}',name) or type(args)!=dict:
            return False
        string=json.dumps(args,ensure_ascii=False,sort_keys=True,indent=2,allow_nan=False)
        if (len(string)>12000 or PRIVATE_BLOB.search(string) or PRIVATE_BLOB.search(question)
                or re.search('[\u202a-\u202e\u2066-\u2069]',string+question)):
            return False
        if ((name=='system_status' and not system_status.is_status(args)) or
                (name=='skill_view' and not skill_reader.is_skill_request(args))):
            return False
        public=None
        if name=='web_extract':
            public=extraction_policy(question,args,verified)
            if public is False:
                return False
        if name in ('read_file','write_file','patch','search_files'):
            raw=args.get('path')
            if isinstance(raw,str) and raw:
                try:
                    if SENSITIVE.search(raw) or SENSITIVE.search(str(Path(raw).expanduser().resolve())):
                        return False
                except (ValueError, OSError, RuntimeError):
                    return False
        with self.cv:
            now=time.monotonic()
            if not self.valid(g) or cancelled.is_set() or now>=deadline or self.pending:
                return False
            # A page or snippet cannot silently lead to private local reads.
            if ((not after_web and is_local_read(name,args)) or public is True
                    or (name=='web_search' and is_daily_search(question,args))):
                return True
            end=min(now+APPROVAL,self.until,deadline)
            p={'id':secrets.token_hex(24),'name':name,'arguments':string,
               'question':question,'end':end,'decision':None}
            self.pending=p
            self.outcome='等待你确认'
            try:
                while p['decision'] is None and self.valid(g) and not cancelled.is_set():
                    remain=end-time.monotonic()
                    if remain<=0:
                        break
                    self.cv.wait(min(remain,0.25))
                allowed=(p['decision'] is True and self.valid(g) and not cancelled.is_set()
                         and time.monotonic()<end)
                if self.valid(g):
                    self.outcome='已确认，正在处理' if allowed else '操作已取消或过期'
                return allowed
            finally:
                if self.pending is p:
                    self.pending=None

    def _limit(self,bucket,limit):
        now=time.monotonic()
        while bucket and bucket[0] < now-60:
            bucket.popleft()
        if len(bucket)>=limit:
            return False
        bucket.append(now)
        return True

    async def http(self,req):
        headers={'Cache-Control':'no-store','X-Frame-Options':'DENY','Referrer-Policy':'same-origin',
                 'X-Content-Type-Options':'nosniff','Cross-Origin-Resource-Policy':'same-origin'}
        def error(code):
            return web.Response(status=code,headers=headers)
        if req.raw_path!='/owner' or not self.host or req.host.lower()!=self.host:
            return error(404)
        if req.method=='GET':
            nonce=secrets.token_urlsafe(22)
            headers['Content-Security-Policy']=(
                "default-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'; "
                "connect-src 'self'; img-src data:; style-src 'nonce-"+nonce+"'; script-src 'nonce-"+nonce+"'")
            return web.Response(text=self.html.replace('__NONCE__',nonce),
                                content_type='text/html',headers=headers)
        if (req.method!='POST' or req.headers.get('Origin')!='https://'+self.host
                or req.headers.get('X-Hermes-Owner')!='1' or req.content_type!='application/json'
                or req.headers.get('Content-Encoding') or req.headers.get('Transfer-Encoding')
                or not 1<=(req.content_length or 0)<=1024):
            return error(403)
        try:
            data=json.loads(await asyncio.wait_for(req.read(),4))
            if type(data)!=dict:
                return error(400)
            fresh=None
            if data.get('action')=='pair':
                supplied=data.get('ticket')
                fresh=self.pair(supplied)
                if not fresh:
                    return error(401 if self._limit(self.probes,30) else 429)
            token=fresh or req.cookies.get(COOKIE)
            result=self.command(token,'state' if fresh else data.get('action'),data.get('id'))
            if result is None:
                return error(401)
            response=web.json_response(result,headers=headers)
            if fresh:
                response.set_cookie(COOKIE,fresh,path='/owner',secure=True,httponly=True,
                                    samesite='Strict',max_age=SESSION)
            return response
        except (ValueError,TypeError,UnicodeError,RecursionError):
            return error(409)
        except (OSError,asyncio.TimeoutError):
            return error(503)
