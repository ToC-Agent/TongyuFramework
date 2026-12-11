import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from tongyu_desktop import feishu_setup as s
from tongyu_desktop.api import BrainError
from tongyu_desktop.feishu_cli import Feishu


def status(scopes, user='ou_test123', verified=True):
    return (0,json.dumps({'brand':'feishu','identity':'user','verified':verified,'identities':{'user':{'openId':user,'userName':'Test','scope':' '.join(scopes)}}}).encode(),b'')

LINK=(0,json.dumps({'verification_url':'https://accounts.feishu.cn/oauth/v1/device/verify?user_code=test','device_code':'secret-device','expires_in':60}).encode(),b'')

class IncrementalTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup)
        self.config=Path(temp.name);(self.config/'config.json').write_text('existing')
        self.cancel=threading.Event();self.events=[]
        p=patch.object(s,'ensure_cli',return_value=['cli']);p.start();self.addCleanup(p.stop)
    def run_flow(self,responses,**kw):
        with patch.object(s,'run_process',side_effect=responses) as proc:
            result=s.connect_account(self.config,self.cancel,lambda t,u:self.events.append((t,u)),**kw)
            return result,[c.args[0] for c in proc.call_args_list]
    def test_partial_exit_preserves_reverified_original(self):
        result,calls=self.run_flow([status(s.SCOPES),LINK,(3,b'',b'SECRET'),status(s.SCOPES)],expand=True,option='docs',expected_id='ou_test123')
        self.assertEqual(set(result['scopes']),s.SCOPES)
        self.assertTrue(result['authorization_partial']);self.assertIn('退出码 3',result['authorization_notice']);self.assertNotIn('SECRET',str(result))
        self.assertIn('--domain',calls[1]);self.assertIn('docs',calls[1]);self.assertNotIn('--recommend',calls[1]);self.assertEqual(calls[-1][1:3],['auth','status'])
        self.assertEqual((self.config/'config.json').read_text(),'existing')
    def test_partial_exit_keeps_newly_granted_scope(self):
        new=set(s.SCOPES)|{'base:record:read'}
        r,_=self.run_flow([status(s.SCOPES),LINK,(3,b'',b''),status(new)],expand=True,option='base')
        self.assertEqual(set(r['scopes']),new);self.assertIn('新增 1',r['authorization_notice'])
    def test_init_failure_rechecks_existing(self):
        r,_=self.run_flow([status(s.SCOPES),(4,b'',b'SECRET'),status(s.SCOPES)],expand=True,option='mail')
        self.assertTrue(r['authorization_partial']);self.assertIn('退出码 4',r['authorization_notice']);self.assertNotIn('SECRET',str(r))
    def test_no_verified_identity_fails_closed(self):
        with self.assertRaisesRegex(BrainError,'未能重新核验'):
            self.run_flow([status(s.SCOPES),LINK,(3,b'',b''),status(s.SCOPES,verified=False)],expand=True,option='base')
    def test_switch_user_rejected(self):
        with self.assertRaisesRegex(BrainError,'身份已变化'):
            self.run_flow([status(s.SCOPES),LINK,(0,b'',b''),status(s.SCOPES,'ou_other123')],expand=True,option='docs',expected_id='ou_test123')
    def test_initial_partial_is_not_global_failure(self):
        r,_=self.run_flow([(3,b'',b''),LINK,(3,b'',b''),status({'search:docs:read'})])
        self.assertTrue(r['authorization_partial']);self.assertEqual(r['scopes'],['search:docs:read'])
    def test_missing_basic_scope_requested_only(self):
        r,calls=self.run_flow([status({'search:docs:read'}),LINK,(0,b'',b''),status(s.SCOPES)],expand=True,option='basic')
        i=calls[1].index('--scope');self.assertEqual(set(calls[1][i+1].split()),s.SCOPES-{'search:docs:read'})
        self.assertFalse(r['authorization_partial'])
    def test_complete_basic_skips_oauth(self):
        r,calls=self.run_flow([status(s.SCOPES)],expand=True,option='basic');self.assertEqual(len(calls),1)
    def test_specific_send_scope(self):
        self.assertEqual(s.auth_flags('send'),['--scope','im:message.send_as_user'])
        with self.assertRaises(BrainError):s.auth_flags('all')
    @patch('tongyu_desktop.feishu_cli.cli_prefix',return_value=['cli'])
    @patch('tongyu_desktop.feishu_cli._execute')
    def test_one_missing_read_scope_does_not_disable_other(self,execute,prefix):
        raw=json.loads(status({'search:docs:read'})[1]);execute.side_effect=[raw,{'ok':True,'identity':'user','data':{'title':'real'}},raw]
        f=Feishu({'id':'ou_test123','name':'Test','config_dir':str(self.config)})
        self.assertIn('real',f.execute('feishu.search',{'query':'report'})['data'])
        with self.assertRaisesRegex(BrainError,'calendar:calendar.event:read'):f.execute('feishu.agenda',{})
        self.assertEqual(execute.call_count,3)
