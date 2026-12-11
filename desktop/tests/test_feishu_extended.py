import json,tempfile,threading,time,unittest,uuid
from pathlib import Path
from unittest.mock import patch,Mock
from tongyu_desktop.api import BrainError
from tongyu_desktop.feishu_cli import Feishu,tool_args,verify_command
from tongyu_desktop.feishu_capabilities import OPERATIONS,WRITE_TOOLS
from tongyu_desktop.feishu_approval import ApprovalGate
from tongyu_desktop.project_tools import ProjectTools

class ExtendedFeishuTests(unittest.TestCase):
    def test_all_operations_have_concrete_schema(self):
        vals={'content':'# Weekly report','doc':'abc123456','pattern':'Old','query':'report','chat_id':'oc_123456','user_id':'ou_123456','text':'Hi','summary':'Review','start':'2026-12-10T10:00:00+08:00','end':'2026-12-10T11:00:00+08:00','description':'Test','assignee':'ou_123456','base_token':'base123456','table_id':'tbl123456','offset':0,'fields':{'Title':'Test'},'record_id':'rec123456','spreadsheet_token':'sheet123456','sheet_id':'abc123','range':'A1:D10','start_cell':'A1','csv':'a,b\nc,d','presentation':'pres123456','title':'Report','message_ids':'om_123456','to':'example@example.org','subject':'Test','body':'Report','path':'report.md','folder_token':'fld123456','file_token':'file123456','space_id':'12345678'}
        for op,(_,cmd,fields,_,_) in OPERATIONS.items():
            with self.subTest(op=op):
                argv=tool_args(op,{k:vals[k] for k in fields})
                self.assertEqual(argv[:len(cmd)],list(cmd));self.assertEqual(argv[-2:],['--as','user']);self.assertNotIn('--yes',argv)
    def test_invalid_input_rejected(self):
        for op,args in [('feishu.doc_create',{'content':'@secret.txt'}),('feishu.doc_create',{'content':'![x](/private.txt)'}),('feishu.send_chat',{'chat_id':'--help','text':'Hi'}),('feishu.doc_append',{'doc':'https://evil.org/docx/abc123456','content':'x'}),('feishu.sheet_write',{'spreadsheet_token':'abc123','sheet_id':'abc123','start_cell':'A1','csv':'=1+2'}),('feishu.mail_send',{'to':'a@example.org,b@example.org','subject':'x','body':'y'}),('feishu.raw',{})]:
            with self.subTest(op=op),self.assertRaises(BrainError):tool_args(op,args)
    @patch('tongyu_desktop.feishu_cli.cli_prefix',return_value=['official.exe'])
    @patch('tongyu_desktop.feishu_cli.verified_identity',return_value={'id':'ou_test1','name':'Alice'})
    @patch('tongyu_desktop.feishu_cli.verify_command')
    @patch('tongyu_desktop.feishu_cli._execute',return_value={'ok':True,'identity':'user','data':{'document_id':'test'}})
    def test_write_approval_and_duplicate(self,execute,help_check,identity,prefix):
        args={'content':'# Test'};f=Feishu({'id':'ou_test1','name':'Alice'})
        with self.assertRaises(BrainError):f.execute('feishu.doc_create',args)
        execute.assert_not_called()
        gate=ApprovalGate();f=Feishu({'id':'ou_test1','name':'Alice'},gate);gate.approve=Mock(side_effect=BrainError('denied'))
        with self.assertRaises(BrainError):f.execute('feishu.doc_create',args)
        execute.assert_not_called();gate.approve.side_effect=None
        self.assertIn('test',f.execute('feishu.doc_create',args)['data']);execute.assert_called_once()
        with self.assertRaises(BrainError):f.execute('feishu.doc_create',args)
        execute.assert_called_once();gate.close()
        with self.assertRaises(BrainError):f.execute('feishu.doc_create',{'content':'Other'})
    @patch('tongyu_desktop.feishu_cli.cli_prefix',return_value=['official.exe'])
    @patch('tongyu_desktop.feishu_cli.verified_identity',return_value={'id':'ou_other','name':'Other'})
    @patch('tongyu_desktop.feishu_cli._execute')
    def test_identity_mismatch(self,execute,identity,prefix):
        with self.assertRaises(BrainError):Feishu({'id':'ou_test1','name':'Alice'}).execute('feishu.contact_search',{'query':'Alice'})
        execute.assert_not_called()
    def test_approval_rendezvous(self):
        g=ApprovalGate();done=[]
        def worker():
            try:g.approve('Send','Exact payload');done.append(True)
            except BrainError:done.append(False)
        t=threading.Thread(target=worker);t.start();req=None
        for _ in range(100):
            req=g.take()
            if req:break
            time.sleep(.005)
        self.assertIsNotNone(req);self.assertEqual(req.detail,'Exact payload');req.resolve(True);t.join(2);self.assertEqual(done,[True])
    def test_workspace_transfer(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td);(root/'report.md').write_text('public report');(root/'.env').write_text('SECRET')
            f=Mock();group={'id':'a'*32,'root':str(root),'name':'test'};t=ProjectTools(group,[],True,f)
            def execute(op,args,private_dir=None):
                if op=='feishu.drive_upload':self.assertEqual((private_dir/'upload.bin').read_text(),'public report')
                else:(private_dir/'download.bin').write_text('downloaded')
                return {'data':'ok'}
            f.execute.side_effect=execute
            self.assertEqual(t.transfer_feishu('feishu.drive_upload',{'path':'report.md','folder_token':'fld123456'})['data'],'ok')
            with self.assertRaises(BrainError):t.transfer_feishu('feishu.drive_upload',{'path':'.env','folder_token':'fld123456'})
            self.assertEqual(t.transfer_feishu('feishu.drive_download',{'path':'new.md','file_token':'file123456'})['saved_relative_path'],'new.md')
            self.assertEqual((root/'new.md').read_text(),'downloaded')
            with self.assertRaises(BrainError):t.transfer_feishu('feishu.drive_download',{'path':'new.md','file_token':'file123456'})
            with self.assertRaises(BrainError):ProjectTools(group,[],False,f).transfer_feishu('feishu.drive_download',{'path':'x.md','file_token':'file123456'})
