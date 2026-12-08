import json
import asyncio
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path

import httpx
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from tongyu_brain.accounts import AccountRegistry, token_hash
from tongyu_brain.db import Database
from tongyu_brain.gateway import create_gateway, BoundedModel
from tongyu_brain.main import create_app
from tests.test_brain import FakeQwen

PASSWORD_A = 'test-password-alpha-123'
PASSWORD_B = 'test-password-beta-123'


def auth(token):
    return {'Authorization': 'Bearer ' + token}


class AccountTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / 'accounts'
        self.registry = AccountRegistry(self.root)
        self.registry.init()
        self.a = self.registry.create('alice', PASSWORD_A)
        self.b = self.registry.create('bob', PASSWORD_B)
        self.app = create_gateway(create_app, self.root, FakeQwen())
        self.client = TestClient(self.app)
        self.client.__enter__()

    def tearDown(self):
        self.client.__exit__(None, None, None)
        self.tmp.cleanup()

    def login(self, user, password):
        r = self.client.post('/api/auth/login', json={'username': user, 'password': password})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.headers['cache-control'], 'no-store')
        return r.json()['access_token']

    def test_login_password_hash_logout_and_expiry(self):
        self.assertEqual(self.client.get('/api/health').json()['authentication'], 'account_password')
        self.assertEqual(self.client.get('/api/sessions').status_code, 401)
        self.assertEqual(self.client.get('/api/agents', headers=auth('test-only-token-not-for-deployment')).status_code, 401)
        self.assertEqual(self.client.post('/api/auth/login', json={'username': 'alice', 'password': 'wrong'}).status_code, 401)
        self.assertEqual(self.client.post('/api/auth/login', json={'username': 'unknown', 'password': 'wrong'}).status_code, 401)
        t = self.login('ALICE', PASSWORD_A)
        me = self.client.get('/api/auth/me', headers=auth(t)).json()
        self.assertEqual(me['account_id'], self.a['account_id'])
        with self.registry.connect() as c:
            row = dict(c.execute('SELECT * FROM accounts WHERE username=?', ('alice',)).fetchone())
            self.assertNotEqual(row['password_hash'], PASSWORD_A)
            self.assertEqual(len(row['salt']), 32)
            self.assertEqual(c.execute('SELECT digest FROM access_tokens').fetchone()[0], token_hash(t))
        self.assertTrue(self.client.post('/api/auth/logout', headers=auth(t)).json()['logged_out'])
        self.assertEqual(self.client.get('/api/sessions', headers=auth(t)).status_code, 401)
        t = self.login('alice', PASSWORD_A)
        with self.registry.connect() as c:
            c.execute('UPDATE access_tokens SET expires_at=0')
        self.assertEqual(self.client.get('/api/auth/me', headers=auth(t)).status_code, 401)

    def test_user_isolation_all_resources(self):
        aa, bb = auth(self.login('alice', PASSWORD_A)), auth(self.login('bob', PASSWORD_B))
        sid = self.client.post('/api/sessions', headers=aa, json={'title': 'private title'}).json()['session_id']
        result = self.client.post('/api/chat', headers=aa, json={'message':'PRIVATE_ALICE','session_id':sid}).json()
        rid = result['request_id']
        self.assertTrue(result['history_saved'])
        self.assertEqual(self.client.get('/api/sessions', headers=bb).json()['items'], [])
        for method, path in [('GET', '/api/sessions/'+sid), ('GET', '/api/sessions/'+sid+'/export'), ('DELETE', '/api/sessions/'+sid)]:
            self.assertEqual(self.client.request(method,path,headers=bb).status_code,404)
        for path in ['/api/chat','/api/chat/stream']:
            self.assertEqual(self.client.post(path,headers=bb,json={'session_id':sid,'message':'spy'}).status_code,404)
        self.assertEqual(self.client.get('/api/traces',headers=bb,params={'session_id':sid}).json()['items'],[])
        self.assertNotIn(sid,self.client.get('/api/traces/export',headers=bb).text)
        self.assertEqual(self.client.post('/api/feedback',headers=bb,json={'request_id':rid,'rating':5}).status_code,404)
        rows = self.client.get('/api/traces',headers=aa,params={'session_id':sid}).json()['items']
        self.assertTrue(rows and all(r['account_id']==self.a['account_id'] for r in rows))
        self.assertIn(self.a['account_id'],self.client.get('/api/sessions/'+sid+'/export',headers=aa).text)
        self.client.put('/api/agents/custom',headers=aa,json={'name':'Private agent','prompt':'Private prompt','enabled':True}).raise_for_status()
        self.assertNotIn('custom',[r['id'] for r in self.client.get('/api/agents',headers=bb).json()['items']])
        tid = self.client.post('/api/tasks',headers=aa,json={'instruction':'slow'}).json()['task_id']
        self.assertEqual(self.client.get('/api/tasks',headers=bb).json()['items'],[])
        for method,path in [('GET','/api/tasks/'+tid),('POST','/api/tasks/'+tid+'/cancel'),('DELETE','/api/tasks/'+tid)]:
            self.assertEqual(self.client.request(method,path,headers=bb).status_code,404)
        self.client.post('/api/tasks/'+tid+'/cancel',headers=aa).raise_for_status()
        device = self.client.post('/api/devices',headers=aa,json={'name':'Alice Desktop'}).json()
        did, dt = device['device_id'], device['device_token']
        self.assertEqual(self.client.get('/api/devices',headers=bb).json()['items'],[])
        self.assertEqual(self.client.delete('/api/devices/'+did,headers=bb).status_code,404)
        self.assertEqual(self.client.post('/api/devices/'+did+'/dispatch',headers=bb,json={'tool':'workspace.list','workspace_id':'test'}).status_code,404)
        self.assertEqual(self.client.get('/api/sessions',headers=auth(dt)).status_code,401)
        with self.assertRaises(WebSocketDisconnect):
            with self.client.websocket_connect('/ws/users/'+self.b['account_id']+'/devices/'+did,headers=auth(dt)) as ws:
                ws.receive_json()
        with self.assertRaises(WebSocketDisconnect):
            with self.client.websocket_connect(device['ws_path'],headers=aa) as ws:
                ws.receive_json()
        with self.client.websocket_connect(device['ws_path'],headers=auth(dt)) as ws:
            self.assertEqual(ws.receive_json()['type'],'hello')
            ws.send_json({'type':'ping'})
            self.assertEqual(ws.receive_json()['type'],'pong')
        self.client.delete('/api/devices/'+did,headers=aa).raise_for_status()
        with self.assertRaises(WebSocketDisconnect):
            with self.client.websocket_connect(device['ws_path'],headers=auth(dt)) as ws:
                ws.receive_json()
        self.assertNotEqual(self.registry.db_path(self.a['account_id']), self.registry.db_path(self.b['account_id']))

    def test_reset_password_revokes_tokens(self):
        t = self.login('alice', PASSWORD_A)
        self.registry.reset_password('alice', 'another-valid-password-123')
        self.assertEqual(self.client.get('/api/auth/me',headers=auth(t)).status_code,401)
        self.assertEqual(self.client.post('/api/auth/login',json={'username':'alice','password':PASSWORD_A}).status_code,401)
        self.login('alice','another-valid-password-123')

    def test_rate_limit(self):
        for i in range(6):
            self.assertEqual(self.client.post('/api/auth/login',json={'username':'alice','password':'wrong'}).status_code,401)
        self.assertEqual(self.client.post('/api/auth/login',json={'username':'alice','password':'wrong'}).status_code,429)

    def test_docs_and_studio(self):
        schema = self.client.get('/openapi.json').json()
        self.assertIn('/api/auth/login', schema['paths'])
        self.assertIn('/api/chat/stream',schema['paths'])
        self.assertEqual(schema['paths']['/api/traces']['get']['security'],[{'AccountBearer':[]}])
        self.assertIn('/api/auth/login',self.client.get('/studio').text)
        self.assertNotIn('Tongyu API token',self.client.get('/studio').text)

    def test_gateway_restart_persists(self):
        token=self.login('alice',PASSWORD_A)
        sid=self.client.post('/api/sessions',headers=auth(token)).json()['session_id']
        self.client.post('/api/chat',headers=auth(token),json={'session_id':sid,'message':'persistent'}).raise_for_status()
        self.client.__exit__(None,None,None)
        self.client=TestClient(create_gateway(create_app,self.root,FakeQwen()))
        self.client.__enter__()
        self.assertEqual(self.client.get('/api/sessions/'+sid,headers=auth(token)).json()['turns'],1)


class ModelCapacityTests(unittest.TestCase):
    def test_shared_model_concurrency(self):
        class Probe:
            model = 'fake'
            current = 0
            peak = 0
            async def chat(self, *args, **kwargs):
                self.current += 1
                self.peak = max(self.peak, self.current)
                await asyncio.sleep(.01)
                self.current -= 1
        async def run():
            provider = Probe()
            model = BoundedModel(provider)
            await asyncio.gather(*(model.chat([]) for _ in range(12)))
            self.assertEqual(provider.peak, 3)
        asyncio.run(run())


class MigrationTests(unittest.TestCase):
    def test_import_once_copy_not_move(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)
            old=Database(root/'legacy.sqlite3')
            old.init()
            sid=old.create_session('legacy')
            old.save_turn(sid,'original','legacy prompt','legacy response',{})
            old.create_device('old device','old-token-hash')
            registry=AccountRegistry(root/'accounts')
            registry.init()
            a=registry.create('owner',PASSWORD_A,old.path)
            copy=Database(registry.db_path(a['account_id']))
            self.assertEqual(copy.session_detail(sid)['turns'],1)
            self.assertEqual(copy.list_devices(),[])
            self.assertEqual(len(old.list_devices()),1)
            self.assertEqual(old.session_detail(sid)['turns'],1)
            with self.assertRaises(ValueError):
                registry.create('other',PASSWORD_B,old.path)
            self.assertEqual(len(registry.list()),1)


class FailureModel(FakeQwen):
    def __init__(self,status):
        self.status=status
        self.calls=0

    async def chat(self,messages,max_tokens=2048,enable_thinking=False):
        if 'orchestration planner' not in messages[0]['content'] and 'cloud text worker' in messages[0]['content']:
            payload=json.loads(messages[-1]['content'])
            if payload['assigned_step']=='plan':
                self.calls+=1
                if self.status==403 or self.calls==1:
                    req=httpx.Request('POST','https://example.invalid/chat')
                    raise httpx.HTTPStatusError('PRIVATE_PROVIDER_ERROR',request=req,response=httpx.Response(self.status,request=req))
        return await super().chat(messages,max_tokens,enable_thinking)


class OrchestrationErrorTests(unittest.TestCase):
    def run_task(self, model):
        with tempfile.TemporaryDirectory() as td:
            with TestClient(create_app(Path(td)/'brain.sqlite3',model,'internal-test-token'),headers=auth('internal-test-token')) as c:
                tid=c.post('/api/tasks',json={'instruction':'diagnose task'}).json()['task_id']
                deadline=time.monotonic()+8
                while time.monotonic()<deadline:
                    task=c.get('/api/tasks/'+tid).json()
                    if task['status'] in ('failed','succeeded'):
                        return task,c.get('/api/traces',params={'task_id':tid}).json()['items']
                    time.sleep(.02)
        self.fail('Task did not terminate')

    def test_nested_error_records_root_cause(self):
        task,events=self.run_task(FailureModel(403))
        self.assertEqual(task['status'],'failed')
        self.assertIn('HTTP 403',task['error'])
        self.assertIn('step=p',task['error'])
        details=[e['details'] for e in events if e['kind']=='task.failure_details'][0]
        self.assertEqual(details['causes'][0]['http_status'],403)
        self.assertEqual(details['causes'][0]['agent_id'],'planner')
        self.assertNotIn('PRIVATE_PROVIDER_ERROR',json.dumps(events))

    def test_transient_retry(self):
        model=FailureModel(429)
        task,events=self.run_task(model)
        self.assertEqual(task['status'],'succeeded')
        self.assertEqual(model.calls,2)
        self.assertEqual(sum(e['kind']=='model.retry' for e in events),1)


if __name__=='__main__':
    unittest.main()
