import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
from tongyu_desktop.api import BrainError
from tongyu_desktop import feishu_setup as s
from tongyu_desktop.feishu_cli import parse_verified_identity, cli_environment, Feishu

APP='https://open.feishu.cn/page/cli?user_code=test'
AUTH='https://accounts.feishu.cn/oauth/v1/device/verify?user_code=test'

def status(scopes=None):
    return {'brand':'feishu','identity':'user','verified':True,'identities':{'user':{'openId':'ou_test123','userName':'Test','scope':' '.join(scopes if scopes is not None else s.SCOPES)}}}

class FlowTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup);self.config=Path(self.temp.name)/'user-a';self.events=[];self.cancel=threading.Event()
    def progress(self,text,url=None):self.events.append((text,url))
    def test_registration_then_oauth(self):
        calls=[]
        def fake(argv,config,cancel,timeout,on_app_url=None):
            calls.append(argv[1:]);self.assertEqual(config,self.config)
            if argv[1:3]==['config','init']:
                on_app_url(APP);(self.config/'config.json').write_text('{}');return 0,b'',b''
            if argv[1:3]==['auth','status']:
                return (0,json.dumps(status([] if len(calls)==2 else s.SCOPES)).encode(),b'')
            if '--no-wait' in argv:
                self.assertEqual(set(argv[argv.index('--scope')+1].split()),s.SCOPES);return 0,json.dumps({'verification_url':AUTH,'device_code':'secret-device','expires_in':60}).encode(),b''
            self.assertIn('--device-code=secret-device',argv);return 0,b'',b''
        with patch.object(s,'ensure_cli',return_value=['cli']),patch.object(s,'run_process',side_effect=fake):
            result=s.connect_account(self.config,self.cancel,self.progress)
        self.assertEqual(result['id'],'ou_test123');self.assertEqual(result['config_dir'],str(self.config));self.assertEqual([u for _,u in self.events if u],[APP,AUTH]);self.assertEqual(len(calls),5)
        self.assertNotIn('secret-device',str(self.events));self.assertNotIn('secret-device',str(result))
    def test_existing_auth_reuses_without_new_app(self):
        self.config.mkdir();(self.config/'config.json').write_text('{}')
        with patch.object(s,'ensure_cli',return_value=['cli']),patch.object(s,'run_process',return_value=(0,json.dumps(status()).encode(),b'')) as proc:
            self.assertEqual(s.connect_account(self.config,self.cancel,self.progress)['id'],'ou_test123')
        self.assertEqual(proc.call_count,1);self.assertEqual(proc.call_args.args[0][1:3],['auth','status']);self.assertFalse(any(u for _,u in self.events))
    def test_existing_config_no_reinit_on_failure(self):
        self.config.mkdir();(self.config/'config.json').write_text('existing')
        with patch.object(s,'ensure_cli',return_value=['cli']),patch.object(s,'run_process',return_value=(1,b'',b'SECRET')) as proc:
            with self.assertRaises(BrainError) as err:s.connect_account(self.config,self.cancel,self.progress)
        self.assertNotIn('SECRET',str(err.exception));self.assertEqual((self.config/'config.json').read_text(),'existing');self.assertFalse(any(c.args[0][1:3]==['config','init'] for c in proc.call_args_list))
    def test_wrong_host_refused(self):
        for u in ['https://open.feishu.cn.evil.com/page/cli?user_code=a','https://open.feishu.cn@evil.com/page/cli?user_code=a','http://open.feishu.cn/page/cli?user_code=a','https://open.feishu.cn/page/other?user_code=a','https://open.feishu.cn:444/page/cli?user_code=a']:
            with self.assertRaises(BrainError):s.authorization_url(u,'app')
        self.assertEqual(s.authorization_url(APP,'app'),APP);self.assertEqual(s.authorization_url(AUTH,'oauth'),AUTH)
    def test_find_registration_link(self):
        self.assertEqual(s.find_registration_url(('ignore https://example.com\n\x1b[32m'+APP+'\x1b[0m\n').encode()),APP)
        self.assertIsNone(s.find_registration_url(b'https://example.com/page/cli?x=1'))
    def test_live_child_stderr_url_before_exit(self):
        script='import sys,time; print('+repr(APP)+',file=sys.stderr,flush=True);time.sleep(.6)'
        seen=[]
        code,_,_=s.run_process([sys.executable,'-c',script],self.config,self.cancel,4,seen.append)
        self.assertEqual(code,0);self.assertEqual(seen,[APP])
    def test_cancel_during_process(self):
        t=threading.Timer(.3,self.cancel.set);t.start();self.addCleanup(t.cancel)
        with self.assertRaises(s.SetupCancelled):s.run_process([sys.executable,'-c','import time; time.sleep(20)'],self.config,self.cancel,4)
    def test_scope_and_identity_must_be_verified(self):
        self.assertEqual(parse_verified_identity(status(),self.config,s.SCOPES)['id'],'ou_test123')
        for data in [status([]),{**status(),'identity':'bot'},{**status(),'verified':False},{**status(),'brand':'lark'}]:
            with self.assertRaises(BrainError):parse_verified_identity(data,self.config,s.SCOPES)
    def test_config_environment_is_scoped(self):
        with patch.dict(os.environ,{'LARKSUITE_CLI_CONFIG_DIR':'unrelated','FEISHU_APP_SECRET':'SECRET','TONGYU_TOKEN':'SECRET','HTTPS_PROXY':'http://localhost:1234'}):
            a=cli_environment(self.config);b=cli_environment(self.config.parent/'user-b')
        self.assertNotEqual(a['LARKSUITE_CLI_CONFIG_DIR'],b['LARKSUITE_CLI_CONFIG_DIR']);self.assertNotIn('FEISHU_APP_SECRET',a);self.assertNotIn('TONGYU_TOKEN',a);self.assertEqual(a['HTTPS_PROXY'],'http://localhost:1234')
    @patch('tongyu_desktop.feishu_cli.cli_prefix',return_value=['cli'])
    @patch('tongyu_desktop.feishu_cli._execute')
    def test_tools_use_same_config(self,execute,prefix):
        identity=parse_verified_identity(status(),self.config,s.SCOPES)
        execute.side_effect=[status(),{'ok':True,'identity':'user','data':{'title':'real','access_token':'secret'}}]
        result=Feishu(identity).execute('feishu.search',{'query':'周报'})
        self.assertIn('real',result['data']);self.assertNotIn('secret',result['data']);self.assertTrue(all(c.kwargs['config_dir']==str(self.config) for c in execute.call_args_list))
    def test_install_path_is_private(self):
        # No real npm or external network in unit tests.
        from unittest.mock import call
        with patch.object(s,'cli_prefix',side_effect=BrainError('missing')),patch.object(s,'config_path',return_value=Path(self.temp.name)/'desktop.json'),patch.object(s,'npm_prefix',return_value=['node','npm-cli.js']),patch.object(s,'run_process',return_value=(0,b'',b'')) as proc,patch.object(s,'package_prefix',return_value=['private-cli']):
            self.assertEqual(s.ensure_cli(self.config,self.cancel,self.progress),['private-cli'])
        argv=proc.call_args_list[0].args[0];self.assertIn('--prefix',argv);self.assertIn(s.PACKAGE,argv);self.assertNotIn('-g',argv)

if __name__=='__main__':unittest.main()
