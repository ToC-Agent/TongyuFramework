import asyncio
import json
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from fastapi.testclient import TestClient
from tongyu_brain.main import create_app
from tongyu_brain.orchestrator import parse_plan

TOKEN='test-only-token-not-for-deployment'
AUTH={'Authorization':'Bearer '+TOKEN}


class FakeQwen:
    model='qwen4-max'
    usage={'prompt_tokens':10,'completion_tokens':5,'total_tokens':15}

    async def chat(self,messages,max_tokens=2048,enable_thinking=False):
        system=messages[0]['content']
        user=messages[-1]['content']
        if 'orchestration planner' in system:
            answer=json.dumps({'steps':[
                {'id':'p','agent_id':'planner','instruction':'plan','depends_on':[]},
                {'id':'c','agent_id':'coder','instruction':'code','depends_on':[]},
                {'id':'r','agent_id':'reviewer','instruction':'review','depends_on':['p','c']}],
                'final_step':'r'})
        elif 'cloud text worker' in system:
            payload=json.loads(user)
            if payload['original_task']=='slow':
                await asyncio.sleep(10)
            answer=payload['assigned_step']+' '+str(payload['dependency_outputs'])
        elif user=='FAIL':
            raise RuntimeError('test error')
        elif user=='RECALL':
            answer=messages[-3]['content'] if len(messages)>2 else 'UNKNOWN'
        else:
            answer='OK'
        reason='length' if user=='TRUNCATE' else 'stop'
        return dict(model=self.model,answer=answer,finish_reason=reason,usage=self.usage)

    async def stream_chat(self,messages,max_tokens=2048,enable_thinking=False):
        result=await self.chat(messages,max_tokens,enable_thinking)
        for ch in result['answer']:
            yield {'type':'delta','text':ch}
        yield {'type':'usage','usage':self.usage}
        yield {'type':'done','finish_reason':result['finish_reason']}


def collect(response):
    events=[json.loads(x[5:]) for x in response.text.splitlines() if x.startswith('data:')]
    return events,''.join(e['text'] for e in events if e['type']=='delta')


class BrainTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.db=Path(self.tmp.name)/'test.sqlite3'
        self.app=create_app(self.db,FakeQwen(),TOKEN)
        self.client=TestClient(self.app,headers=AUTH)
        self.client.__enter__()

    def tearDown(self):
        self.client.__exit__(None,None,None)
        self.tmp.cleanup()

    def session(self):
        r=self.client.post('/api/sessions')
        self.assertEqual(r.status_code,200)
        return r.json()['session_id']

    def chat(self,sid,text,stream=False):
        return self.client.post('/api/chat'+('/stream' if stream else ''),json={'session_id':sid,'message':text})

    def test_health_auth_schema_and_legacy(self):
        self.assertEqual(self.client.get('/api/health').json()['version'],'0.5.0')
        self.assertEqual(self.client.post('/api/chat',headers={'Authorization':'Bearer bad'},json={'message':'hello'}).status_code,401)
        self.assertEqual(self.client.post('/api/chat',json={'message':''}).status_code,422)
        self.assertEqual(self.client.get('/api/sessions/notfound').status_code,404)
        r=self.client.post('/api/chat',json={'message':'hello'}).json()
        self.assertFalse(r['history_saved'])
        self.assertIsNone(r['session_id'])
        self.assertEqual(self.client.get('/studio').status_code,200)
        self.assertEqual(self.client.get('/openapi.json').status_code,200)

    def test_bidirectional_sessions_and_persistence(self):
        a,b=self.session(),self.session()
        self.assertTrue(self.chat(a,'ALPHA').json()['history_saved'])
        events,text=collect(self.chat(b,'BETA',True))
        self.assertTrue(events[-1]['history_saved'])
        events,text=collect(self.chat(a,'RECALL',True))
        self.assertEqual(text,'ALPHA')
        self.assertTrue(all(e['session_id']==a for e in events))
        self.assertEqual(self.chat(b,'RECALL').json()['answer'],'BETA')
        for sid in (a,b):
            self.assertEqual(self.client.get('/api/sessions/'+sid).json()['turns'],2)
        # New service instance with the same database.
        app2=create_app(self.db,FakeQwen(),TOKEN)
        with TestClient(app2,headers=AUTH) as c:
            self.assertEqual(c.get('/api/sessions/'+a).json()['turns'],2)
            self.assertEqual(c.get('/api/sessions/'+b).json()['messages'][0]['content'],'BETA')

    def test_failure_truncation_and_trace_export(self):
        sid=self.session()
        first=self.chat(sid,'PRIVATE_TEST_TEXT').json()
        self.assertFalse(self.chat(sid,'TRUNCATE').json()['history_saved'])
        ev,_=collect(self.chat(sid,'TRUNCATE',True))
        self.assertFalse(ev[-1]['history_saved'])
        self.assertEqual(self.chat(sid,'FAIL').status_code,502)
        ev,_=collect(self.chat(sid,'FAIL',True))
        self.assertEqual(ev[-1]['type'],'error')
        self.assertEqual(self.client.get('/api/sessions/'+sid).json()['turns'],1)
        self.assertEqual(self.client.post('/api/feedback',json={'request_id':first['request_id'],'rating':5}).status_code,200)
        trace=self.client.get('/api/traces/export',params={'session_id':sid}).text
        self.assertNotIn('PRIVATE_TEST_TEXT',trace)
        self.assertIn('chat.failed',trace)
        self.assertIn('user.feedback',trace)
        self.assertIn('PRIVATE_TEST_TEXT',self.client.get('/api/sessions/'+sid+'/export').text)
        items=self.client.get('/api/traces',params={'session_id':sid,'limit':2}).json()
        self.assertEqual(len(items['items']),2)
        later=self.client.get('/api/traces',params={'session_id':sid,'after_id':items['next_after_id']}).json()
        self.assertTrue(all(e['id']>items['next_after_id'] for e in later['items']))
        self.assertEqual(self.client.delete('/api/sessions/'+sid).status_code,200)
        self.assertEqual(self.client.get('/api/sessions/'+sid).status_code,404)
        self.assertEqual(self.client.get('/api/traces',params={'session_id':sid}).json()['items'],[])

    def test_context_window(self):
        sid=self.session()
        for i in range(13):
            self.chat(sid,f'turn{i}')
        self.assertEqual(self.client.get('/api/sessions/'+sid).json()['turns'],13)
        self.assertEqual(len(self.app.state.db.history(sid)),24)
        self.assertEqual(self.app.state.db.history(sid)[0]['content'],'turn1')

    def test_agents_and_dag(self):
        self.assertEqual(len(self.client.get('/api/agents').json()['items']),6)
        r=self.client.put('/api/agents/custom',json={'name':'Custom','prompt':'Help with tasks','enabled':True})
        self.assertEqual(r.status_code,200)
        r=self.client.post('/api/tasks',json={'instruction':'test DAG'})
        self.assertEqual(r.status_code,202)
        tid=r.json()['task_id']
        deadline=time.monotonic()+5
        while time.monotonic()<deadline:
            task=self.client.get('/api/tasks/'+tid).json()
            if task['status'] in ('succeeded','failed'):
                break
            time.sleep(.02)
        self.assertEqual(task['status'],'succeeded')
        self.assertEqual(len(task['steps']),3)
        self.assertTrue(all(x['status']=='succeeded' for x in task['steps']))
        self.assertIn('plan',task['result'])
        self.assertIn('code',task['result'])
        self.assertEqual(len(self.client.get('/api/traces',params={'task_id':tid,'kind':'model.call'}).json()['items']),4)
        self.assertEqual(self.client.post('/api/tasks/'+tid+'/cancel').json()['cancelled'],False)

    def test_task_cancel(self):
        tid=self.client.post('/api/tasks',json={'instruction':'slow'}).json()['task_id']
        result=self.client.post('/api/tasks/'+tid+'/cancel').json()
        self.assertTrue(result['cancelled'])
        self.assertEqual(result['status'],'cancelled')

    def test_reject_invalid_plan(self):
        agent={'planner':{}}
        for dep in ('s','missing'):
            with self.assertRaises(ValueError):
                parse_plan(json.dumps({'steps':[{'id':'s','agent_id':'planner','instruction':'test','depends_on':[dep]}],'final_step':'s'}),agent)

    def test_device_roundtrip(self):
        device=self.client.post('/api/devices',json={'name':'Mock Windows'}).json()
        did,token=device['device_id'],device['device_token']
        route='/api/devices/'+did+'/dispatch'
        command={'tool':'workspace.list','workspace_id':'test','path':'.'}
        self.assertEqual(self.client.post(route,json=command).status_code,409)
        self.assertEqual(self.client.post('/api/chat',headers={'Authorization':'Bearer '+token},json={'message':'test'}).status_code,401)
        with self.client.websocket_connect('/ws/devices/'+did,headers={'Authorization':'Bearer '+token}) as ws:
            self.assertEqual(ws.receive_json()['type'],'hello')
            ws.send_json({'type':'ping'})
            self.assertEqual(ws.receive_json()['type'],'pong')
            self.assertEqual(self.client.post(route,json={**command,'path':'../escape'}).status_code,422)
            self.assertEqual(self.client.post(route,json={**command,'tool':'shell'}).status_code,422)
            with ThreadPoolExecutor(max_workers=1) as pool:
                future=pool.submit(self.client.post,route,json=command)
                received=ws.receive_json()
                self.assertEqual(received['type'],'command')
                ws.send_json({'type':'result','command_id':received['command_id'],'ok':True,'output':'MOCK_RESULT'})
                response=future.result(timeout=5)
                self.assertEqual(response.status_code,200)
                self.assertEqual(response.json()['output'],'MOCK_RESULT')
            self.assertTrue(self.client.get('/api/devices').json()['items'][0]['online'])
        self.assertNotIn('MOCK_RESULT',self.client.get('/api/traces/export').text)


if __name__=='__main__':
    unittest.main(verbosity=2)
