import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import httpx
from tongyu_desktop.api import BrainAPI, BrainError
from tongyu_desktop.connection import ConnectionSettings, Tunnel, ConnectionErrorSafe
from tongyu_desktop.settings import load_preferences, save_preferences, secret_scope
from tongyu_desktop.client import DesktopClient

SID='a'*32
RID='b'*32
AID='c'*32
TOKEN='example-test-token-not-real'


def response_events(events):
    return httpx.Response(200, headers={'content-type':'text/event-stream'}, content=''.join('data: '+json.dumps(e)+'\n\n' for e in events).encode())


def event(kind, **extra):
    return {'request_id':RID, 'session_id':SID, 'type':kind, **extra}


class ApiTests(unittest.TestCase):
    def make(self, stream_events=None):
        self.requests=[]
        def handle(req):
            self.requests.append(req)
            path=req.url.path
            if path=='/api/health':
                return httpx.Response(200,json={'service':'Tongyu Brain','version':'0.3.0','status':'online','authentication':'account_password','model':'mock'})
            if path=='/api/auth/login':
                self.assertEqual(json.loads(req.content),{'username':'owner','password':'test-password'})
                self.assertNotIn('authorization',req.headers)
                return httpx.Response(200,json={'access_token':TOKEN})
            self.assertEqual(req.headers['authorization'],'Bearer '+TOKEN)
            if path=='/api/auth/me':
                return httpx.Response(200,json={'account_id':AID,'username':'owner'})
            if path=='/api/auth/logout':
                return httpx.Response(200,json={'logged_out':True})
            if path=='/api/sessions' and req.method=='POST':
                return httpx.Response(200,json={'session_id':SID})
            if path=='/api/sessions':
                return httpx.Response(200,json={'items':[{'id':SID,'title':'Test'}]})
            if path=='/api/sessions/'+SID:
                return httpx.Response(200,json={'session_id':SID,'messages':[],'turns':0})
            if path=='/api/chat/stream':
                self.assertEqual(json.loads(req.content),{'session_id':SID,'message':'hello'})
                return response_events(stream_events if stream_events is not None else [event('start'),event('delta',text='你好'),event('delta',text='世界'),event('usage',usage={'total_tokens':5}),event('done',finish_reason='stop',history_saved=True)])
            raise AssertionError(path)
        client=BrainAPI('http://127.0.0.1:18760',httpx.MockTransport(handle))
        self.addCleanup(client.close)
        return client

    def test_login_history_and_stream(self):
        c=self.make(); self.assertEqual(c.health()['version'],'0.3.0'); self.assertEqual(c.login('owner','test-password')['account_id'],AID)
        self.assertEqual(c.sessions()[0]['id'],SID); self.assertEqual(c.create_session('Test'),SID); self.assertEqual(c.history(SID)['turns'],0)
        chunks=[]; result=c.stream(SID,'hello',chunks.append)
        self.assertEqual(chunks,['你好','世界']); self.assertTrue(result['complete']); self.assertEqual(result['usage']['total_tokens'],5)
        c.logout(); self.assertEqual(c.token,'')

    def test_web604_progress(self):
        c=self.make([event('start'),event('web_progress',stage='started'),event('web_progress',stage='completed',sources=2),event('delta',text='answer'),event('done',finish_reason='stop',history_saved=True)])
        c.resume('owner',TOKEN);chunks=[];progress=[]
        result=c.stream(SID,'hello',chunks.append,progress.append)
        self.assertEqual(chunks,['answer']);self.assertTrue(result['complete']);self.assertEqual(len(progress),2);self.assertIn('2',progress[-1])

    def test_resume(self):
        c=self.make(); self.assertEqual(c.resume('OWNER',TOKEN)['account_id'],AID)
        with self.assertRaises(BrainError): c.resume('other',TOKEN)
        self.assertEqual(c.token,'')

    def test_truncated_answer_not_complete(self):
        c=self.make([event('start'),event('delta',text='partial'),event('done',finish_reason='length',history_saved=False)])
        c.resume('owner',TOKEN); self.assertFalse(c.stream(SID,'hello',lambda _:None)['complete'])

    def test_missing_done(self):
        c=self.make([event('start'),event('delta',text='partial')]); c.resume('owner',TOKEN)
        with self.assertRaises(BrainError): c.stream(SID,'hello',lambda _:None)

    def test_wrong_session_or_request_id(self):
        for events in ([event('start'),{**event('delta',text='x'),'session_id':'d'*32}], [event('start'),{**event('delta',text='x'),'request_id':'d'*32}]):
            c=self.make(events); c.resume('owner',TOKEN)
            with self.assertRaises(BrainError): c.stream(SID,'hello',lambda _:None)

    def test_error_after_200(self):
        c=self.make([event('start'),event('error')]); c.resume('owner',TOKEN)
        with self.assertRaises(BrainError): c.stream(SID,'hello',lambda _:None)

    def test_trusted_https_or_loopback_and_no_redirects(self):
        for url in ('http://example.com','http://localhost:18760','https://user@example.com','https://example.com/path','https://example.com?secret=x','http://user@127.0.0.1:18760','http://127.0.0.1:18760/other'):
            with self.assertRaises(BrainError): BrainAPI(url)
        secure=BrainAPI('https://brain.example.test'); self.addCleanup(secure.close); self.assertEqual(secure.websocket_origin,'wss://brain.example.test')
        t=Tunnel(ConnectionSettings(mode='https',brain_url='https://brain.example.test')); self.assertEqual(t.open(),'https://brain.example.test'); t.close()
        c=BrainAPI('http://127.0.0.1:18760',httpx.MockTransport(lambda r:httpx.Response(302,headers={'location':'http://example.com'})))
        self.addCleanup(c.close)
        with self.assertRaises(BrainError): c.health()


class ConnectionTests(unittest.TestCase):
    def test_existing_forward_mode(self):
        t=Tunnel(ConnectionSettings(mode='forwarded')); self.assertEqual(t.open(),'http://127.0.0.1:18760'); t.close()

    def test_no_unknown_host_file(self):
        with self.assertRaises(ConnectionErrorSafe): ConnectionSettings(host='example.invalid',ssh_user='test',known_hosts='missing-test-known-hosts').validate()

    def test_preferences_no_secrets_and_scope(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'preferences.json'; settings=ConnectionSettings(host='example.invalid',ssh_user='test')
            save_preferences(settings,'owner',True,p)
            self.assertEqual(load_preferences(p),(settings,'owner',True)); self.assertNotIn('password',p.read_text())
            self.assertNotEqual(secret_scope(settings,'owner'),secret_scope(settings,'other'))
            with self.assertRaises(ValueError): secret_scope(ConnectionSettings(mode='forwarded'),'owner')

    def test_forwarded_no_vault(self):
        d=DesktopClient()
        with patch('tongyu_desktop.client.BrainAPI') as api, patch('tongyu_desktop.client.Vault') as vault, patch('tongyu_desktop.client.save_preferences'):
            api.return_value.health.return_value={'model':'mock'}; api.return_value.login.return_value={'username':'owner'}; api.return_value.sessions.return_value=[]
            d.connect(ConnectionSettings(mode='forwarded'),'owner','pw','',True)
            vault.assert_not_called(); self.assertFalse(d.remember); d.disconnect()


if __name__=='__main__': unittest.main()
