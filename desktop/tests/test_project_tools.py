import json,tempfile,unittest,uuid
from pathlib import Path
from unittest.mock import patch
from tongyu_desktop.project_tools import ProjectTools
from tongyu_desktop.feishu_cli import Feishu,tool_args,doc_ref,verified_identity
from tongyu_desktop.api import BrainError

class ProjectTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)/'repo';self.root.mkdir()
        (self.root/'models').mkdir();(self.root/'datasets').mkdir()
        (self.root/'models/net.py').write_text('SIZE = 4\n',encoding='utf-8')
        (self.root/'train.py').write_text('from models.net import SIZE\nprint(SIZE)\n',encoding='utf-8')
        (self.root/'datasets/loader.py').write_text('BATCH = 8\n',encoding='utf-8')
        (self.root/'datasets/patients.csv').write_text('patient data',encoding='utf-8')
        (self.root/'.env').write_text('TOKEN=private')
        (self.root/'config.py').write_text('API_KEY = "abcdefghijklmnop"')
        self.group={'id':'a'*32,'root':str(self.root),'name':'repo'}
    def run_tool(self,t,tool,args):
        return t.execute({'command_id':uuid.uuid4().hex,'tool':tool,'args':args})
    def test_discover_read_search(self):
        t=ProjectTools(self.group,[],False)
        r=t.list_files('.',0);self.assertIn('datasets/loader.py',r['files']);self.assertNotIn('datasets/patients.csv',r['files']);self.assertNotIn('.env',r['files'])
        self.assertEqual(t.read('models/net.py',0)['text'],'SIZE = 4\n')
        self.assertIn('train.py',[m['path'] for m in t.search('SIZE','.',0)['matches']])
        with self.assertRaises(BrainError):t.read('config.py',0)
    def test_scope_and_permissions(self):
        t=ProjectTools(self.group,['train.py'],False)
        self.assertEqual(t.list_files('.',0)['files'],['train.py'])
        for path in ['../outside.py','models/net.py','.env','C:/secret.py','datasets/patients.csv']:
            with self.assertRaises(BrainError):t.read(path,0)
        with self.assertRaises(BrainError):t.replace('train.py','x','print','pass')
    def test_multi_round_stage_and_apply(self):
        t=ProjectTools(self.group,[],True);a=t.read('models/net.py',0)
        t.replace('models/net.py',a['digest'],'4','8')
        self.assertEqual((self.root/'models/net.py').read_text(),'SIZE = 4\n')
        with self.assertRaises(BrainError):t.replace('models/net.py',a['digest'],'8','16')
        b=t.read('models/net.py',0);self.assertTrue(b['staged']);t.replace('models/net.py',b['digest'],'8','16')
        d=t.read('train.py',0);t.replace('train.py',d['digest'],'print(SIZE)','print(SIZE * 2)')
        t.create('models/helper.py','def f(): return 1\n');self.assertFalse((self.root/'models/helper.py').exists());self.assertIn('helper',str(t.list_files('models',0)))
        backup=t.apply('models/net.py',self.root.parent/'backups');self.assertEqual(backup.read_text(),'SIZE = 4\n');self.assertEqual((self.root/'models/net.py').read_text(),'SIZE = 16\n')
        (self.root/'train.py').write_text('external change')
        with self.assertRaises(BrainError):t.apply('train.py',self.root.parent/'backups')
        t.apply('models/helper.py',self.root.parent/'backups');self.assertTrue((self.root/'models/helper.py').exists())
    def test_repeated_command_is_not_reexecuted(self):
        t=ProjectTools(self.group,[],True);a=t.read('models/net.py',0)
        c={'command_id':uuid.uuid4().hex,'tool':'workspace.replace','args':{'path':'models/net.py','digest':a['digest'],'old':'4','new':'8'}}
        self.assertTrue(t.execute(c)['ok']);self.assertTrue(t.execute(c)['ok']);self.assertEqual(t.calls,1)
        with self.assertRaises(BrainError):t.execute({**c,'tool':'workspace.read'})
    def test_chunk_and_links(self):
        t=ProjectTools(self.group,[],False);(self.root/'long.py').write_text('x'*14000)
        r=t.read('long.py',0);self.assertEqual(r['next_offset'],6500);self.assertEqual(t.read('long.py',6500)['text'],'x'*6500)
        try:(self.root/'link.py').symlink_to(self.root/'train.py')
        except OSError:return
        with self.assertRaises(BrainError):t.read('link.py',0)

class FeishuTests(unittest.TestCase):
    def test_read_only_argv(self):
        self.assertIn('--as',tool_args('feishu.fetch',{'doc':'https://team.feishu.cn/docx/abc123456'}));self.assertIn('--query=x; whoami',tool_args('feishu.search',{'query':'x; whoami'}))
        for doc in ['https://feishu.cn.evil.com/docx/123456','file:///etc/passwd','@secret','--help']:
            with self.assertRaises(BrainError):doc_ref(doc)
        with self.assertRaises(BrainError):tool_args('feishu.raw',{})
    @patch('tongyu_desktop.feishu_cli.cli_prefix',return_value=['official-exe'])
    @patch('tongyu_desktop.feishu_cli._execute')
    def test_identity_check_and_scrub(self,call,prefix):
        call.return_value={'verified':True,'identities':{'user':{'openId':'ou_test123','userName':'Alice'}}}
        identity=verified_identity();f=Feishu(identity)
        call.side_effect=[call.return_value,{'ok':True,'identity':'user','data':{'title':'doc','access_token':'SECRET'}}]
        r=f.execute('feishu.search',{'query':'doc'});self.assertIn('doc',r['data']);self.assertNotIn('SECRET',r['data'])
        call.side_effect=None;call.return_value={'verified':True,'identities':{'user':{'openId':'ou_other123'}}}
        with self.assertRaises(BrainError):f.execute('feishu.agenda',{})
