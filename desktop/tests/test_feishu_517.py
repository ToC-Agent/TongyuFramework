import json
import sys
import unittest
import uuid
from unittest.mock import Mock
from tongyu_desktop.feishu_cli import FeishuDiagnostic, diagnostic_from_cli, _execute, bounded_result
from tongyu_desktop.project_tools import ProjectTools

class Feishu517Tests(unittest.TestCase):
    def test_structured_cli_error_no_raw_credentials(self):
        err=json.dumps({'ok':False,'identity':'user','error':{'type':'authorization','code':99991679,'message':'SECRET TOKEN','hint':'SECRET HINT'}}).encode()
        exc=diagnostic_from_cli(b'',err,3)
        self.assertEqual(exc.diagnostic,{'category':'authorization','code':99991679,'exit_code':3});self.assertNotIn('SECRET',str(exc))
    def test_real_local_child_error_propagation(self):
        code='import sys,json;print(json.dumps({"ok":False,"error":{"type":"network","code":503,"message":"PRIVATE"}}),file=sys.stderr);sys.exit(4)'
        with self.assertRaises(FeishuDiagnostic) as cm:_execute([sys.executable],['-c',code])
        self.assertEqual(cm.exception.diagnostic,{'category':'network','code':503,'exit_code':4});self.assertNotIn('PRIVATE',str(cm.exception))
    def test_unknown_and_malformed_diagnostics_fail_safely(self):
        self.assertEqual(diagnostic_from_cli(b'',b'not-json',2).diagnostic,{'category':'validation','exit_code':2})
        self.assertEqual(diagnostic_from_cli(b'{"ok":false,"error":{"type":[]}}',b'',3).diagnostic,{'category':'unknown','exit_code':3})
    def test_error_reaches_brain_in_existing_reply_protocol(self):
        connector=Mock();connector.execute.side_effect=FeishuDiagnostic('authorization',99991679,3)
        t=ProjectTools(None,[],False,connector)
        cmd={'command_id':uuid.uuid4().hex,'tool':'feishu.search','args':{'query':'report'}}
        r=t.execute(cmd);self.assertFalse(r['ok']);self.assertEqual(set(r),{'command_id','ok','output'});self.assertEqual(json.loads(r['output'])['diagnostic']['code'],99991679)
        self.assertEqual(t.execute(cmd),r);connector.execute.assert_called_once()
    def test_search_metadata_preserved_with_valid_json(self):
        data={'results':[{'title':'Weekly report','result_meta':{'url':'https://example.feishu.cn/docx/test123','doc_types':'DOCX','update_time_iso':'2026-12-01T00:00:00Z'},'text':'x'*50000,'access_token':'SECRET'}],'total':1,'has_more':False}
        r=bounded_result('feishu.search',data);parsed=json.loads(r['data'])
        self.assertEqual(parsed['results'][0]['url'],'https://example.feishu.cn/docx/test123');self.assertEqual(parsed['results'][0]['doc_types'],'DOCX');self.assertNotIn('SECRET',r['data']);self.assertLess(len(json.dumps(r,ensure_ascii=False)),14000)
    def test_search_empty_and_large_metadata(self):
        r=bounded_result('feishu.search',{'results':None,'total':0,'has_more':False})
        self.assertEqual(json.loads(r['data'])['results'],[])
        data={'results':[{'title':'x'*680,'entity_id':'a'*680,'result_meta':{'url':'https://example.feishu.cn/docx/'+('a'*600),'doc_types':'DOCX'}} for _ in range(10)],'total':10,'has_more':False}
        r=bounded_result('feishu.search',data);parsed=json.loads(r['data']);self.assertTrue(r['truncated']);self.assertEqual(parsed['returned_count'],len(parsed['results']));self.assertLess(len(json.dumps(r,ensure_ascii=False)),14000)
    def test_escaped_payload_stays_within_existing_limit(self):
        r=bounded_result('feishu.fetch',{'content':'"\\\n'*10000})
        self.assertTrue(r['truncated']);self.assertLess(len(json.dumps(r,ensure_ascii=False)),14000)
