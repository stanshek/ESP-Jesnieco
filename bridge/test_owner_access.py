import asyncio
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import AsyncMock, Mock, patch
from aiohttp.test_utils import TestClient,TestServer

import legacy_voice as voice_server
import owner_access as a
import owner_runtime


class AccessTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.dir=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.access=a.Access(self.dir,'unit.invalid','<script nonce="__NONCE__"></script>')
        self.core=Mock()
        self.core.ask.return_value='ordinary'
        self.client=TestClient(TestServer(voice_server.make_app(self.core,self.access)))
        await self.client.start_server()
        self.headers={'Origin':'https://unit.invalid','Host':'unit.invalid','X-Hermes-Owner':'1'}
        self.enterContext(patch.object(voice_server,'device_key',lambda:'b'*64))
        self.enterContext(patch.object(voice_server,'transcribe',AsyncMock(return_value='test')))
        self.enterContext(patch.object(voice_server,'speak',lambda _:b''))

    async def asyncTearDown(self):
        a.revoke(self.dir)
        await self.client.close()

    def pair(self):
        self.cookie=self.access.pair(a.ticket(self.dir))
        return self.access.grant()

    async def op(self,action,**opt):
        return await self.client.post('/owner',headers=self.headers,json=dict(action=action,**opt))

    async def speak(self):
        return await self.client.post('/voice',data=b'\x00\x04'*5000,
                          headers={'Authorization':'Bearer '+'b'*64})

    async def test_pair_requires_unique_invitation(self):
        secret=a.ticket(self.dir)
        r=await self.op('pair',ticket=secret)
        self.assertEqual(r.status,200)
        self.assertTrue((await r.json())['unlocked'])
        c=r.cookies[a.COOKIE]
        self.assertTrue(c['secure'] and c['httponly'])
        self.assertEqual(c['samesite'],'Strict')
        self.assertEqual((await self.op('pair',ticket=secret)).status,401)
        self.assertNotIn(c.value,(self.dir/'owner-phone.json').read_text())
        self.assertNotIn(secret,(self.dir/'owner-invite.json').read_text())
        self.headers['Cookie']=a.COOKIE+'='+c.value
        self.assertEqual((await self.op('unlock')).status,409)
        self.assertTrue(self.access.grant())
        self.assertEqual((await self.op('lock')).status,200)
        self.assertFalse(self.access.grant())

    async def test_device_cannot_be_owner(self):
        self.headers['Authorization']='Bearer '+'b'*64
        self.assertEqual((await self.op('resume')).status,401)
        self.headers['Cookie']=a.COOKIE+'='+'b'*64
        self.assertEqual((await self.op('resume')).status,401)
        self.pair()
        self.headers['Cookie']=a.COOKIE+'='+self.cookie
        self.headers['Origin']='https://attacker.invalid'
        self.assertEqual((await self.op('lock')).status,403)
        self.headers['Host']='attacker.invalid'
        self.assertEqual((await self.op('resume')).status,404)
        self.assertTrue(self.access.grant())

    async def test_one_shot(self):
        g=self.pair()
        result=asyncio.create_task(asyncio.to_thread(self.access.authorize,g,'test','terminal',
                    {'command':'pwd'},time.monotonic()+3,threading.Event()))
        for _ in range(40):
            p=self.access.command(self.cookie,'state')['pending']
            if p: break
            await asyncio.sleep(.01)
        self.assertEqual(json.loads(p['arguments']),{'command':'pwd'})
        with self.assertRaises(ValueError): self.access.command(self.cookie,'approve','stale')
        self.access.command(self.cookie,'approve',p['id'])
        self.assertTrue(await result)
        with self.assertRaises(ValueError): self.access.command(self.cookie,'approve',p['id'])

    async def test_lock_pending_and_revoke(self):
        g=self.pair()
        task=asyncio.create_task(asyncio.to_thread(self.access.authorize,g,'test','write_file',
                          {'path':'demo'},time.monotonic()+4,threading.Event()))
        await asyncio.sleep(.1)
        self.assertTrue(self.access.command(self.cookie,'state')['pending'])
        self.access.history.append('old-private-message')
        self.access.command(self.cookie,'lock')
        self.assertFalse(await task)
        self.assertFalse(self.access.history)
        self.access.command(self.cookie,'resume')
        self.assertFalse(self.access.valid(g))
        a.revoke(self.dir)
        self.assertIsNone(self.access.grant())
        self.assertIsNone(self.access.command(self.cookie,'resume'))

    async def test_read_policy(self):
        for name in ['terminal','patch','web_search','write_file','computer_use',
                     'mcp__agora__memory_write','memory','unknown','browser_exec']:
            self.assertFalse(a.is_local_read(name,{}))
        self.assertTrue(a.is_local_read('skills_list',{}))
        self.assertFalse(a.is_local_read('read_file',{'path':'~/.hermes/.env'}))
        self.assertFalse(a.is_local_read('read_file',{'path':'~/Library/Application Support/Jesnieco Voice/device.key'}))
        self.assertFalse(a.is_local_read('read_file',{'path':'~/Documents/../.omlx/agent-api-key'}))

    async def test_expiry_no_replay(self):
        g=self.pair()
        self.access.until=time.monotonic()-1
        self.assertIsNone(self.access.grant())
        self.assertFalse(self.access.authorize(g,'test','skills_list',{},time.monotonic()+2,threading.Event()))
        self.assertFalse(self.access.command(self.cookie,'state')['unlocked'])

    async def test_locked_and_personal_transcripts_are_separate(self):
        with patch.object(owner_runtime,'invoke',return_value='private') as inv:
            first=await self.speak()
            self.assertIn(b'ordinary',await first.read())
            self.assertFalse(inv.called)
            self.pair()
            second=await self.speak()
            self.assertIn(b'private',await second.read())
            self.assertEqual(inv.call_args.args[3],[])
            self.access.command(self.cookie,'lock')
            self.assertFalse(self.access.history)
            third=await self.speak()
            self.assertIn(b'ordinary',await third.read())
            self.assertEqual(inv.call_count,1)
            self.assertEqual(self.core.ask.call_count,2)

    async def test_expired_confirmation(self):
        g=self.pair()
        self.assertFalse(await asyncio.to_thread(self.access.authorize,g,'test','terminal',
                         {'command':'pwd'},time.monotonic()+.05,threading.Event()))
        self.assertIsNone(self.access.command(self.cookie,'state')['pending'])


    async def test_expired_voice_keeps_pairing_and_hides_reply(self):
        self.pair()
        def revoke_while_speaking(text):
            self.access.command(self.cookie,'lock')
            return b'private-audio'
        with patch.object(owner_runtime,'invoke',return_value='private'), \
             patch.object(voice_server,'speak',revoke_while_speaking):
            result=await self.speak()
        self.assertEqual(result.status,200)
        self.assertEqual((await result.read())[4:],owner_runtime.REVOKED.encode())

    async def test_expired_device_budget_and_sensitive_file(self):
        g=self.pair()
        with patch.object(owner_runtime,'invoke') as execute:
            self.assertEqual(owner_runtime.ask(self.access,g,'test',threading.Event(),
                                               time.monotonic()-1),owner_runtime.TIMEOUT)
            execute.assert_not_called()
        self.assertFalse(a.is_local_read('session_search',{'profile':'other'}))
        self.assertFalse(a.is_local_read('session_search',{'session_id':'other/s'}))
        self.assertFalse(a.is_local_read('search_files',{'path':'~/Documents','target':'content'}))
        self.assertFalse(self.access.authorize(g,'test','read_file',{'path':'~/.omlx/agent-api-key'},
                              time.monotonic()+.1,threading.Event()))

    async def test_daily_persists_beyond_five_minutes_without_renewal(self):
        g=self.pair()
        with patch.object(owner_runtime,'invoke',return_value='private'):
            self.assertEqual((await self.speak()).status,200)
        self.assertTrue(self.access.history)
        start=self.access.until
        clock=time.monotonic()
        with patch.object(a,'time',Mock(monotonic=lambda:clock+601,time=time.time)):
            self.assertTrue(self.access.valid(g))
            self.assertFalse(self.access.history)
            self.assertEqual(start,self.access.until)
            for name,args in [('skills_list',{}),('mcp__agora__kb_list',{}),
                              ('computer_use',{'action':'list_apps'})]:
                self.assertTrue(self.access.authorize(g,'test',name,args,clock+605,threading.Event()))
                self.assertIsNone(self.access.pending)
        self.assertTrue(a.Access(self.dir,'unit.invalid','').grant())

    async def test_only_list_apps_is_automatic(self):
        self.assertTrue(a.is_local_read('computer_use',{'action':'list_apps'}))
        for args in ({'action':'capture'},{'action':'list_windows'},{'action':'click'},
                     {'action':'type'},{'action':'focus_app'},{'action':'list_apps','extra':'x'}):
            self.assertFalse(a.is_local_read('computer_use',args))
        self.assertTrue(a.is_local_read('skill_view',{'name':'demo'}))
        self.assertFalse(a.is_local_read('skill_view',{'name':'demo','file_path':'../elsewhere'}))

    async def test_existing_pairing_lock_and_resume_survive_restarts(self):
        previous={'hash':a.digest('1'*64),'until':time.time()+86400}
        a.write_record(self.dir,'owner-phone.json',previous)
        make=lambda:a.Access(self.dir,'unit.invalid','')
        gate=make()
        state=gate.command('1'*64,'state')
        self.assertEqual(state['mode'],'daily-v1')
        self.assertTrue(state['unlocked'])
        self.assertTrue(gate.grant())
        self.assertEqual(a.phone(self.dir),previous)
        gate.command('1'*64,'lock')
        locked=make()
        self.assertIsNone(locked.grant())
        self.assertIsNone(locked.command('2'*64,'resume'))
        self.assertIsNone(locked.grant())
        with self.assertRaises(ValueError): locked.command('1'*64,'unlock')
        self.assertTrue(locked.command('1'*64,'resume')['unlocked'])
        self.assertTrue(make().grant())
        self.assertEqual(a.phone(self.dir)['until'],previous['until'])

    async def test_replacement_and_expired_pairing(self):
        old=self.pair()
        retired=self.cookie
        self.pair()
        self.assertIsNone(self.access.command(retired,'state'))
        self.assertFalse(self.access.valid(old))
        now=a.phone(self.dir)
        for bad in (dict(now,until=time.time()-1),dict(now,paused='false'),
                    dict(now,hash='x'),dict(now,until=time.time()+a.SESSION*2)):
            a.write_record(self.dir,'owner-phone.json',bad)
            self.assertIsNone(a.Access(self.dir,'unit.invalid','').grant())
            self.assertIsNone(self.access.command(self.cookie,'resume'))
        self.assertIsNone(self.access.grant())

    async def test_denied_or_expired_action_never_grants_the_next(self):
        g=self.pair()
        task=asyncio.create_task(asyncio.to_thread(self.access.authorize,g,'test','terminal',
                          {'command':'pwd'},time.monotonic()+3,threading.Event()))
        for _ in range(40):
            p=self.access.command(self.cookie,'state')['pending']
            if p: break
            await asyncio.sleep(.01)
        self.access.command(self.cookie,'deny',p['id'])
        self.assertFalse(await task)
        with self.assertRaises(ValueError):
            self.access.command(self.cookie,'approve',p['id'])
        self.assertTrue(self.access.valid(g))
        self.assertFalse(await asyncio.to_thread(self.access.authorize,g,'test','write_file',
                         {'path':'test'},time.monotonic()+.05,threading.Event()))
        self.assertTrue(self.access.valid(g))

    async def test_search_without_phone_for_spoken_terms(self):
        g=self.pair()
        for utterance,terms in [
            ('请联网搜索一下乐鑫科技官网。','乐鑫科技 官网'),
            ('搜一下，上海今天的天气。','上海今天天气'),
            ('查一下今天北京气温', '北京 今天 气温'),
            ('查一查 ESP 32 S3 的官方资料','ESP32-S3 官方资料'),
            ('请查最新的 A I 新闻','AI 新闻'),
        ]:
            self.assertTrue(self.access.authorize(g,utterance,'web_search',
                            {'query':terms,'limit':5},time.monotonic()+.1,threading.Event()))
            self.assertIsNone(self.access.pending)
        self.access.command(self.cookie,'lock')
        self.assertFalse(self.access.authorize(g,'新闻','web_search',
                         {'query':'新闻'},time.monotonic()+1,threading.Event()))

    async def test_search_cannot_silently_add_private_context(self):
        for args in [
            {}, {'query':None}, {'query':'  '}, {'query':'新闻','limit':True},
            {'query':'新闻','limit':11}, {'query':'新闻','extra':'private'},
            {'query':'新闻','limit':0}, {'query':'新闻','urls':[]},
        ]:
            self.assertFalse(a.is_daily_search('新闻',args))
        # NANP reserves 555-0100 through 555-0199 for fictional numbers.
        for value in ['邮箱 reader@example.com','验证码 123456','202 555 0147',
                      'http://example.invalid','example.com官网','文件 /Users/x',
                      '10.2.3.4','密 码','搜索\n新闻','密钥','文'*121]:
            self.assertFalse(a.is_daily_search('查一下'+value,{'query':value}),value)
        self.assertFalse(a.is_daily_search('帮我查天气',{'query':'其他城市 天气'}))
        self.assertFalse(a.is_daily_search('查上一份文件',{'query':'文件里的私人标记'}))

    async def test_unspoken_or_sensitive_terms_and_extraction_need_decisions(self):
        g=self.pair()
        for name,args in [('web_search',{'query':'家庭地址 天气'}),
                          ('web_search',{'query':'2025550147'}),
                          ('web_extract',{'urls':['https://example.com']})]:
            q='查天气 2025550147'
            task=asyncio.create_task(asyncio.to_thread(self.access.authorize,g,q,name,args,
                              time.monotonic()+3,threading.Event()))
            for _ in range(30):
                p=self.access.command(self.cookie,'state')['pending']
                if p: break
                await asyncio.sleep(.01)
            self.assertIsNotNone(p)
            self.assertEqual(json.loads(p['arguments']),args)
            self.access.command(self.cookie,'deny',p['id'])
            self.assertFalse(await task)

    async def test_public_pages_from_speech_and_authentic_hits(self):
        g=self.pair()
        page='https://example.org/guide'
        for q,links,evidence in [('请朗读 '+page+' 的正文',[page],[]),
                                ('请读 example.org 的首页',['https://example.org/'],[]),
                                ('总结这两页',[page,'https://example.com/news?id=123'],
                                 [page,'https://example.com/news?id=123'])]:
            result=self.access.authorize(g,q,'web_extract',{'urls':links},
                                 time.monotonic()+.1,threading.Event(),evidence,bool(evidence))
            self.assertTrue(result)
            self.assertIsNone(self.access.pending)
        self.access.command(self.cookie,'lock')
        self.assertFalse(self.access.authorize(g,page,'web_extract',{'urls':[page]},
                                 time.monotonic()+.1,threading.Event(),[page]))

    async def test_public_page_controls(self):
        page='https://example.com/article'
        def check(link):
            return a.extraction_policy('读网页',{'urls':[link]},[link])
        for url in ['file:///tmp/example','http://localhost/', 'http://192.168.0.4',
                    'http://[::1]/','https://service.internal','http://host.local',
                    'https://fixture.example.ts.net','https://example.com:8443/',
                    'https://user:pass@example.com','https://example.com/login',
                    page+'?access_token=temporary',page+'?signature=temp',
                    page+'#ticket=demo',page+'/%2e%2e/secret',page+'/%40demo',
                    {'url':page}]:
            self.assertIs(check(url),False,url)
        for url in [page+'?newsId=12345&page=3',page+'?lang=zh-CN',
                    page+'/a-long-page-slug-with-a-lot-of-separate-words']:
            self.assertIs(check(url),True)
        for url in [page+'?url=other',page+'?q=anything','https://bit.ly/demo']:
            self.assertIsNone(check(url))
        self.assertIs(a.extraction_policy('读网页',{'urls':[page],'verified':[page]},[]),False)
        self.assertIsNone(a.extraction_policy('读网页',{'urls':[page]},[]))
        self.assertIsNone(a.extraction_policy('读网页',{'urls':[page+'/other']},[page]))
        self.assertIsNone(a.extraction_policy('读网页',{'urls':[page]*3},[page]))
        self.assertIsNone(a.extraction_policy('读网页',{'urls':[page],'char_limit':26000},[page]))
        self.assertIsNone(a.extraction_policy('读 https://example.com/private',{'urls':['https://example.com']},[]))

    async def test_web_content_cannot_silently_read_local_data(self):
        g=self.pair()
        for name,args in [('mcp__agora__memory_search',{'query':'demo'}),
                          ('computer_use',{'action':'list_apps'}),('session_search',{'query':'demo'}),
                          ('system_status',{'topic':'disk'}), ('terminal',{'command':'uname -s'}),
                          ('skill_view',{'name':'demo'}), ('search_files',{'pattern':'keyword'}),
                          ('search_files',{'pattern':'会议','file_glob':'*.{pdf,doc,docx}'}),
                          ('terminal',{'command':'pwd'}),('write_file',{'path':'demo.txt'})]:
            call=asyncio.create_task(asyncio.to_thread(self.access.authorize,g,'读网页',name,args,
                                     time.monotonic()+2,threading.Event(),[],True))
            for _ in range(40):
                p=self.access.command(self.cookie,'state')['pending']
                if p: break
                await asyncio.sleep(.01)
            self.assertEqual(p['name'],name)
            self.access.command(self.cookie,'deny',p['id'])
            self.assertFalse(await call)

    async def test_daily_read_permits_and_manual_lock(self):
        g=self.pair()
        for name,args in [('system_status',{}),('system_status',{'topic':'memory'}),
                          ('skill_view',{'name':'pdf'}),
                          ('skill_view',{'name':'pdf','file_path':'references/guide.md'}),
                          ('search_files',{'pattern':'测试关键字'}),
                          ('search_files',{'pattern':'项目','file_glob':'*.PDF','path':'~/Downloads'}),
                          ('search_files',{'pattern':'项目','file_glob':'*.doc*','path':'~/Desktop'}),
                          ('search_files',{'pattern':'项目','file_glob':'**/*.{pdf,doc,docx}'}),
                          ('search_files',{'target':'content','path':'~/Documents','pattern':'hello'}),
                          ('terminal',{'command':'uname -s'}),('terminal',{'command':'df -h /'})]:
            self.assertTrue(self.access.authorize(g,'test',name,args,time.monotonic()+.1,threading.Event()))
            self.assertIsNone(self.access.pending)
        self.access.command(self.cookie,'lock')
        self.assertFalse(self.access.authorize(g,'test','system_status',{},time.monotonic()+1,threading.Event()))

    async def test_protected_actions_are_not_status_requests(self):
        g=self.pair()
        for name,args in [('terminal',{'command':'uname -s && printf 1'}),
                          ('terminal',{'command':'df -h / > test.txt'}),
                          ('terminal',{'command':'uptime','workdir':'/tmp'}),
                          ('terminal',{'command':'date','background':True}),
                          ('search_files',{'pattern':'claim','path':'/tmp'}),
                          ('search_files',{'pattern':'claim','path':'~/.ssh'}),
                          ('search_files',{'pattern':'会议','file_glob':'*.pdf','path':'~/Library'}),
                          ('search_files',{'pattern':'会议','file_glob':'*.{pdf,../docx}'}),
                          ('read_file',{'path':'~/Documents/合同.docx'}),
                          ('system_status',{'topic':'disk','command':'pwd'}),
                          ('skill_view',{'name':'pdf','file_path':'../../other.txt'}),
                          ('memory',{'action':'add','content':'sample'}),
                          ('write_file',{'path':'~/Documents/test.txt'})]:
            self.assertFalse(a.is_local_read(name,args))
            self.assertFalse(await asyncio.to_thread(self.access.authorize,g,'test',name,args,
                             time.monotonic()+.025,threading.Event()))
            self.assertIsNone(self.access.pending)
