"""Real loopback HTTP/SSE/WS integration, isolated test DB, no Qwen or SSH."""
import json
import socket
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from contextlib import contextmanager

ROOT=Path(__file__).resolve().parent
sys.path[:0]=[str(ROOT/'brain'),str(ROOT/'desktop')]
import uvicorn
from tongyu_brain.accounts import AccountRegistry
from tongyu_brain.catalog import SharedCatalog
from tongyu_brain.main import create_app
from tongyu_brain.gateway import create_gateway
from tongyu_brain.dev_server import MockModel
from tongyu_desktop.api import BrainAPI, BrainError
from tongyu_desktop.executor import run_device_check
from tongyu_desktop.workflow import Workflow

@contextmanager
def server(db):
    sock=socket.socket(socket.AF_INET,socket.SOCK_STREAM)
    sock.bind(('127.0.0.1',0)); sock.listen(128)
    port=sock.getsockname()[1]
    srv=uvicorn.Server(uvicorn.Config(create_gateway(create_app,db,MockModel()),log_level='error',access_log=False, lifespan='on'))
    thread=threading.Thread(target=lambda:srv.run(sockets=[sock]),daemon=True); thread.start()
    try:
        deadline=time.monotonic()+10
        while not srv.started and thread.is_alive() and time.monotonic()<deadline: time.sleep(.02)
        if not srv.started: raise RuntimeError('Development server failed to start')
        yield f'http://127.0.0.1:{port}'
    finally:
        srv.should_exit=True; thread.join(12); sock.close()
        if thread.is_alive(): raise RuntimeError('Development server did not stop')

class Integration(unittest.TestCase):
    def test_workbench_end_to_end(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td); db=root/'accounts'; registry=AccountRegistry(db); registry.init()
            password='test-only-password-123!'
            with server(db) as url:
                a=BrainAPI(url); b=BrainAPI(url)
                self.addCleanup(a.close); self.addCleanup(b.close)
                self.assertIn('OFFLINE MOCK',a.health()['model'])
                a.register('alice',password); a.login('alice',password)
                with self.assertRaises(BrainError): b.register('alice',password)
                b.register('bob',password); b.login('bob',password)
                self.assertNotEqual(a.identity['account_id'],b.identity['account_id'])
                sid=a.create_session('Integration')
                self.assertTrue(a.stream(sid,'ALICE-PRIVATE-831',lambda _:None)['complete'])
                self.assertIn('ALICE-PRIVATE-831',a.stream(sid,'Recall prior',lambda _:None)['answer'])
                self.assertEqual(a.history(sid)['turns'],2)
                with self.assertRaises(BrainError): b.history(sid)
                self.assertFalse(b.sessions())
                a.put_agent('alice_research','Research employee','Summarize evidence',True)
                self.assertIn('alice_research',[x['id'] for x in a.agents()]); self.assertNotIn('alice_research',[x['id'] for x in b.agents()])
                caps=a.capabilities(); self.assertTrue(caps['experts']); self.assertEqual(caps['experts'],b.capabilities()['experts']); self.assertTrue(caps['teams']); self.assertIn('outline',[x['id'] for x in caps['skills']])
                with self.assertRaises(BrainError): a.put_agent('research','Hijack','private override',True)
                catalog=SharedCatalog(db); new=catalog.read().model_dump(); new['version']+=1; next(x for x in new['agents'] if x['id']=='research')['name']='Research v2'; catalog.publish(new)
                for client in (a,b):
                    self.assertEqual(next(x for x in client.agents() if x['id']=='research')['name'],'Research v2')
                public_a=a.create_job('ALICE-PUBLIC-PRIVATE',employee_id='research'); public_b=b.create_job('BOB-PUBLIC-PRIVATE',employee_id='research')
                self.assertIn('ALICE-PUBLIC-PRIVATE',Workflow(a).wait(public_a,timeout=12,interval=.1)['result']); self.assertNotIn('ALICE-PUBLIC-PRIVATE',Workflow(b).wait(public_b,timeout=12,interval=.1)['result'])
                team=a.create_job('Public team test',team_id='research-team')
                team_result=Workflow(a).wait(team,timeout=12,interval=.1); self.assertEqual(team_result['status'],'succeeded'); self.assertTrue({x['agent_id'] for x in team_result['steps']} <= {'planner','research','reviewer'})
                note=a.add_note('Private report','ALICE-REFERENCE-942')['id']
                self.assertEqual(a.note(note)['content'],'ALICE-REFERENCE-942'); self.assertEqual(len(a.notes('ALICE-REFERENCE')),1)
                self.assertFalse(b.notes());
                with self.assertRaises(BrainError): b.note(note)
                tid=a.create_job('Summarize report',employee_id='alice_research',skill_id='outline',library_query='ALICE-REFERENCE')
                result=Workflow(a).wait(tid,timeout=12,interval=.1)
                self.assertEqual(result['status'],'succeeded'); self.assertEqual(result['steps'][0]['agent_id'],'alice_research'); self.assertIn('ALICE-REFERENCE',result['result'])
                multi=a.create_task('Create and review a short project plan')
                self.assertEqual(Workflow(a).wait(multi,timeout=12,interval=.1)['status'],'succeeded'); self.assertEqual(len(a.task(multi)['steps']),2)
                with self.assertRaises(BrainError): b.task(tid)
                f=root/'local.txt';f.write_text('local file verification',encoding='utf-8')
                device=run_device_check(a,f); self.assertTrue(device['revoked']); self.assertEqual(device['output'],'local file verification')
                a.export_data(root/'a.jsonl'); b.export_data(root/'b.jsonl')
                rows=[json.loads(line) for line in (root/'a.jsonl').read_text(encoding='utf-8').splitlines()]
                self.assertTrue(all(row['account_id']==a.identity['account_id'] for row in rows)); self.assertIn('interaction_output',{r['record_type'] for r in rows})
                for kind in ('interaction_turn','task','employee_step','trace'): self.assertIn(kind,{r['record_type'] for r in rows})
                self.assertIn('ALICE-PRIVATE-831',(root/'a.jsonl').read_text(encoding='utf-8')); self.assertNotIn('ALICE-PRIVATE-831',(root/'b.jsonl').read_text(encoding='utf-8'))
                self.assertNotIn(a.token,(root/'a.jsonl').read_text(encoding='utf-8'))
                schedule=a.create_schedule('One-shot scheduled test',3,'alice_research')['id']
                a.logout(); b.logout(); a.close(); b.close()
            # Pending schedules must dispatch on restart even before the account logs in.
            with server(db) as url:
                time.sleep(4)
                a=BrainAPI(url); self.addCleanup(a.close); a.login('alice',password)
                scheduled=next(x for x in a.schedules() if x['id']==schedule)
                self.assertEqual(scheduled['status'],'submitted'); self.assertEqual(Workflow(a).wait(scheduled['task_id'],timeout=12,interval=.1)['status'],'succeeded')
                self.assertEqual(a.history(sid)['turns'],2); a.logout(); a.close()

if __name__=='__main__': unittest.main(verbosity=2)
