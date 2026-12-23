import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import metrics, extra
from tongyu_desktop.workspace import WorkspaceStore
from tongyu_desktop.api import BrainError

SID='1'*32
RID='2'*32
AID='3'*32

class MockAPI:
    identity={'account_id':AID}
    def history(self,sid):
        if sid!=SID:raise BrainError('resource missing')
        return {'messages':[{'role':'user','content':'a'},{'role':'assistant','content':'b'}]}
    def task(self,tid):raise BrainError('not found')
    def _request(self,method,path,params=None,**kw):
        assert method=='GET' and path=='/api/traces'
        assert params['session_id']==SID
        if params['kind']=='chat.completed':
            return {'items':[{'kind':'chat.completed','request_id':RID,'details':{'model':'qwen','usage':{'prompt_tokens':100,'completion_tokens':25,'total_tokens':125,'prompt_tokens_details':{'cached_tokens':60}},'latency_ms':2500}}],'next_after_id':1}
        return {'items':[{'kind':'web.completed','request_id':RID}],'next_after_id':2}

class MetricsTest(unittest.TestCase):
    def test_history_metrics(self):
        m=metrics.session_metrics(MockAPI(),SID)
        self.assertEqual(m['rounds'],1)
        self.assertEqual(m['recorded_steps'],2)
        self.assertEqual(m['total_tokens'],125)
        self.assertEqual(m['cache_hit_rate'],60)
        self.assertEqual(m['avg_output_tps'],10)
        self.assertEqual(m['models'],['qwen'])
    def test_missing_and_partial_no_fabrication(self):
        r=[{'kind':'chat.completed','request_id':'a','details':{'usage':{'prompt_tokens':10,'completion_tokens':3}}},{'kind':'chat.completed','request_id':'b','details':{}}]
        m=metrics.summarise(r,2,False)
        self.assertEqual(m['total_tokens'],13)
        self.assertEqual(m['usage_covered'],1)
        self.assertIsNone(m['cache_hit_rate'])
        self.assertIsNone(m['avg_output_tps'])
        self.assertFalse(m['trace_complete'])
    def test_zero_and_invalid_cache(self):
        self.assertEqual(metrics.usage_fields({'prompt_tokens':10,'completion_tokens':0,'prompt_tokens_details':{'cached_tokens':0}}),(10,0,10,0))
        self.assertEqual(metrics.usage_fields({'prompt_tokens':10,'completion_tokens':5,'prompt_cache_hit_tokens':11}),(10,5,15,None))
    def test_deduplicate(self):
        e={'kind':'chat.completed','request_id':'a','details':{'usage':{'total_tokens':7}}}
        m=metrics.summarise([e,e],1)
        self.assertEqual(m['total_tokens'],7)

class GroupsTest(unittest.TestCase):
    def test_local_account_scope(self):
        with tempfile.TemporaryDirectory() as tmp:
            base=Path(tmp)
            with patch.object(extra,'WorkspaceStore',side_effect=lambda aid,origin: WorkspaceStore(aid,origin,base=base)):
                g=extra.dispatch(MockAPI(),'group_create',{'name':'论文'})
                self.assertEqual(g['root'],'')
                extra.dispatch(MockAPI(),'group_rename',{'id':g['id'],'name':'研究'})
                v=extra.dispatch(MockAPI(),'group_bind',{'group_id':g['id'],'kind':'session','id':SID,'title':'测试'})
                self.assertEqual(v['history'][0]['group_id'],g['id'])
                self.assertEqual(v['groups'][0]['name'],'研究')
                self.assertEqual(WorkspaceStore('4'*32,'http://192.168.100.202:18760',base=base).groups,[])
                with self.assertRaises(BrainError):
                    extra.dispatch(MockAPI(),'group_bind',{'group_id':g['id'],'kind':'task','id':RID,'title':'测试'})
                with self.assertRaises(BrainError):
                    extra.dispatch(MockAPI(),'project',{'group':g['id'],'instruction':'读取文件'})
                v=extra.dispatch(MockAPI(),'group_bind',{'group_id':'','kind':'session','id':SID,'title':''})
                self.assertEqual(v['history'],[])
                extra.dispatch(MockAPI(),'remove',{'id':g['id']})
                self.assertEqual(extra.dispatch(MockAPI(),'workspace_state',{}),{'groups':[],'history':[]})

if __name__=='__main__':unittest.main()
