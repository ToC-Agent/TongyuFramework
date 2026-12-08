import json
import tempfile
import unittest
from pathlib import Path
from fastapi.testclient import TestClient
from tongyu_brain.accounts import AccountRegistry
from tongyu_brain.catalog import SharedCatalog
from tongyu_brain.db import Database, DEFAULT_AGENTS
from tongyu_brain.gateway import create_gateway
from tongyu_brain.main import create_app
from tongyu_brain.dev_server import MockModel


class SharedFrameworkTests(unittest.TestCase):
    def test_direct_registration_and_single_harness(self):
        with tempfile.TemporaryDirectory() as td:
            app=create_gateway(create_app,Path(td),MockModel())
            with TestClient(app) as c:
                def account(name):
                    pw='private-test-password-'+name
                    reg=c.post('/api/auth/register',json={'username':name,'password':pw})
                    self.assertEqual(reg.status_code,201,reg.text)
                    r=c.post('/api/auth/login',json={'username':name,'password':pw}).json()
                    h={'Authorization':'Bearer '+r['access_token']}
                    self.assertEqual(c.get('/api/agents',headers=h).status_code,200)
                    return r['account_id'],h
                a,ha=account('alice'); b,hb=account('bob')
                self.assertNotEqual(a,b)
                children=app.state.runtime.apps
                self.assertIs(children[a][0].state.harness,children[b][0].state.harness)
                self.assertIs(children[a][0].state.db.catalog,children[b][0].state.db.catalog)
                self.assertEqual(c.get('/api/agents',headers=ha).json(),c.get('/api/agents',headers=hb).json())
                self.assertEqual(c.put('/api/agents/research',headers=ha,json={'name':'x','prompt':'x','enabled':True}).status_code,403)
                bad=c.post('/api/auth/register',json={'username':'short','password':'secret'})
                self.assertEqual(bad.status_code,422); self.assertNotIn('secret',bad.text)
                sid=c.post('/api/sessions',headers=ha,json={'title':'delete test'}).json()['session_id']
                c.post('/api/chat',headers=ha,json={'session_id':sid,'message':'DELETE-PRIVATE-TEST'}).raise_for_status()
                self.assertIn('DELETE-PRIVATE-TEST',c.get('/api/workbench/export',headers=ha).text)
                c.delete('/api/sessions/'+sid,headers=ha).raise_for_status()
                self.assertNotIn('DELETE-PRIVATE-TEST',c.get('/api/workbench/export',headers=ha).text)

    def test_legacy_private_agent_migration(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td); path=root/'legacy.sqlite3'
            old=Database(path); old.init()
            old.put_agent('research','Customized old researcher','Private old prompt',True)
            old.put_agent('mine','My expert','My prompt',True)
            sid=old.create_session('legacy'); old.save_turn(sid,'legacy-request','old input','old answer',{})
            with old.connect() as c:
                c.execute('CREATE TABLE schedules(id TEXT, employee_id TEXT, status TEXT)')
                c.execute("INSERT INTO schedules VALUES('old','research','scheduled')")
            db=Database(path,catalog=SharedCatalog(root)); db.init(); db.init()
            agents=db.agents(); shared=[x for x in agents if x['scope']=='public']; private=[x for x in agents if x['scope']=='private']
            self.assertEqual(len(shared),len(DEFAULT_AGENTS)); self.assertEqual(len(private),2)
            migrated=next(x for x in private if x['name']=='Customized old researcher'); self.assertTrue(migrated['id'].startswith('legacy-'))
            self.assertEqual(db.history(sid)[-1]['content'],'old answer')
            with db.connect() as c:self.assertEqual(c.execute('SELECT employee_id FROM schedules').fetchone()[0],migrated['id'])
            self.assertEqual(next(x for x in shared if x['id']=='research')['scope'],'public')

    def test_catalog_validation_and_publication(self):
        with tempfile.TemporaryDirectory() as td:
            catalog=SharedCatalog(td); first=catalog.read().model_dump(); bad=json.loads(json.dumps(first)); bad['version']=2; bad['teams'][0]['members']=['unknown','reviewer']
            with self.assertRaises(ValueError):catalog.publish(bad)
            self.assertEqual(catalog.read().version,1)
            first['version']=2; first['agents'][0]['name']='New general'; self.assertEqual(catalog.publish(first),2)
            self.assertEqual(SharedCatalog(td).read().agents[0].name,'New general')
            with self.assertRaises(ValueError):catalog.publish(first)
