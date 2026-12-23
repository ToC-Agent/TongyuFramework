import json, unittest
from unittest.mock import patch
import httpx
import bridge
from tongyu_desktop.api import BrainAPI, BrainError
from tongyu_desktop.connection import BRAIN_ORIGIN
SID='1'*32; RID='2'*32; AID='3'*32
class BridgeTest(unittest.TestCase):
    def setUp(self):
        bridge.api=None
        self.calls=[]
        self.incoming=[]
        def handler(req):
            self.calls.append((req.method, req.url.path,req.headers.get('authorization'),json.loads(req.content) if req.content else None))
            p=req.url.path
            if p=='/api/health':return httpx.Response(200,json={'service':'Tongyu Brain','authentication':'account_password','status':'online'})
            if p=='/api/auth/login':return httpx.Response(200,json={'access_token':'mock-token'})
            if p=='/api/auth/me':return httpx.Response(200,json={'username':'tester','account_id':AID})
            if p=='/api/sessions':return httpx.Response(200,json={'items':[]})
            if p=='/api/chat/stream':
                events=[{'type':'start'},{'type':'delta','text':'OK'},{'type':'usage','usage':{'total_tokens':7}},{'type':'done','finish_reason':'stop','history_saved':True}]
                return httpx.Response(200,headers={'content-type':'text/event-stream'},text='\n\n'.join('data: '+json.dumps(dict(e,session_id=SID,request_id=RID)) for e in events)+'\n\n')
            if p=='/api/auth/logout':return httpx.Response(200,json={})
            return httpx.Response(404)
        self.p=patch.object(bridge,'BrainAPI',side_effect=lambda origin:BrainAPI(origin,transport=httpx.MockTransport(handler)))
        self.p.start()
        self.addCleanup(self.p.stop)
    def tearDown(self):
        if bridge.api:bridge.api.close();bridge.api=None
    def test_login_and_archive(self):
        with self.assertRaises(BrainError):bridge.dispatch('sessions',{},'x')
        who=bridge.dispatch('login',{'username':'tester','password':'example-password'},'x')
        self.assertEqual(who,{'username':'tester','account_id':AID})
        self.assertEqual(bridge.dispatch('sessions',{},'x'),[])
        with patch.object(bridge,'send',side_effect=self.incoming.append):
            result=bridge.dispatch('stream',{'sid':SID,'message':'hi','plain':True},'x')
            self.assertTrue(result['complete'])
            self.assertEqual(''.join(e['text'] for e in self.incoming if e.get('event')=='delta'),'OK')
            self.assertTrue(any(e.get('event')=='progress' and 'Brain 已接收' in e['text'] for e in self.incoming))
            self.assertIsNone(result['turn_metrics']['cache_hit_rate'])
            self.assertTrue(self.calls[-1][3]['lake_plain'])
            bridge.dispatch('stream',{'sid':SID,'message':'file','plain':False},'y')
            self.assertFalse(self.calls[-1][3].get('lake_plain',False))
        self.assertEqual(self.calls[-1][2],'Bearer mock-token')
        bridge.dispatch('logout',{},'x')
        with self.assertRaises(BrainError):bridge.dispatch('sessions',{},'x')
    def test_allowlist(self):
        bridge.dispatch('login',{'username':'tester','password':'example-password'},'x')
        with self.assertRaises(BrainError):bridge.dispatch('_request',{},'x')
if __name__=='__main__': unittest.main()
