import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

import httpx
from tongyu_desktop.api import BrainAPI, BrainError
from tongyu_desktop.workspace import (WorkspaceStore,make_context,parse_edits,apply_edit,
    save_new,relative_path,relative_selection,MAX_TEXT_BYTES,extract_document,Edit)


def block(path,content):
    return '修改建议\n```tongyu_files\n'+json.dumps({'edits':[{'path':path,'content':content}]},ensure_ascii=False)+'\n```'


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.base=Path(self.temp.name);self.root=self.base/'project';self.root.mkdir()
        self.store=WorkspaceStore('a'*32,'https://brain.example:58043',self.base/'meta')
        self.group=self.store.add(self.root,'论文项目')
        self.file=self.root/'paper.md';self.file.write_text('原标题\n样本为 10。\n',encoding='utf-8')

    def context(self,edit=True,paths=None):return make_context(self.group,paths if paths is not None else ['paper.md'],'润色论文，保留实验数值。',edit)

    def test_group_persistence_and_origin_account_isolation(self):
        self.assertEqual(self.store.add(self.root)['id'],self.group['id'])
        self.store.bind(self.group['id'],'session','b'*32,'论文润色')
        other=WorkspaceStore('b'*32,'https://brain.example:58043',self.base/'meta')
        origin=WorkspaceStore('a'*32,'https://other.example',self.base/'meta')
        self.assertEqual(other.groups,[]);self.assertEqual(origin.groups,[])
        reload=WorkspaceStore('a'*32,'https://brain.example:58043',self.base/'meta')
        self.assertEqual(reload.group_for('session','b'*32),self.group)
        self.assertNotIn('样本为',reload.path.read_text())
        reload.remove(self.group['id']);self.assertTrue(self.file.is_file());self.assertIsNone(reload.group_for('session','b'*32))

    def test_snapshot_exact_files_and_no_absolute_path(self):
        (self.root/'private.txt').write_text('not-selected-secret')
        ctx,wire=self.context(False)
        self.assertIn('样本为 10',wire);self.assertNotIn('not-selected-secret',wire);self.assertNotIn(str(self.root),wire)
        self.assertFalse(ctx.edit);self.assertEqual(ctx.files[0].path,'paper.md')
        self.assertEqual(parse_edits(ctx,block('paper.md','changed')),[])

    def test_relative_and_outside_rejection(self):
        for value in ['../a.txt','/tmp/a.txt','C:/file.txt','a\\b.txt','a/../b.txt','.env','foo/.git/config','CON.txt','a.txt:stream','a//b.txt','a.txt.','.', 'CON .txt']:
            with self.subTest(value=value),self.assertRaises(BrainError):relative_path(value)
        external=self.base/'outside.txt';external.write_text('outside')
        with self.assertRaises(BrainError):relative_selection(self.root,external)
        with self.assertRaises(BrainError):self.context(paths=['../outside.txt'])
        self.assertEqual(relative_selection(self.root,self.file),'paper.md')

    def test_links_and_special_paths(self):
        outside=self.base/'outside.txt';outside.write_text('outside')
        link=self.root/'link.txt'
        try:link.symlink_to(outside)
        except (OSError,NotImplementedError):self.skipTest('no symlink permission')
        with self.assertRaises(BrainError):self.context(paths=['link.txt'])
        self.assertEqual(outside.read_text(),'outside')

    def test_limits_and_duplicate(self):
        (self.root/'long.txt').write_bytes(b'x'*(MAX_TEXT_BYTES+1))
        with self.assertRaises(BrainError):self.context(paths=['long.txt'])
        (self.root/'long.txt').write_text('a'*17000)
        with self.assertRaises(BrainError):self.context(paths=['long.txt'])
        with self.assertRaises(BrainError):self.context(paths=['paper.md','paper.md'])
        with self.assertRaises(BrainError):self.context(paths=['paper.md']*9)
        (self.root/'bad.txt').write_bytes(b'\xff\xff')
        with self.assertRaises(BrainError):self.context(paths=['bad.txt'])

    def test_review_and_write_preserves_original_backup(self):
        ctx,_=self.context();edits=parse_edits(ctx,block('paper.md','新标题\n样本为 10。\n'))
        self.assertEqual(len(edits),1);self.assertEqual(self.file.read_text(encoding='utf-8'),'原标题\n样本为 10。\n')
        backup=apply_edit(ctx,edits[0],self.store.directory/'backups')
        self.assertEqual(self.file.read_text(encoding='utf-8'),'新标题\n样本为 10。\n')
        self.assertEqual(backup.read_text(encoding='utf-8'),'原标题\n样本为 10。\n')
        with self.assertRaises(BrainError):apply_edit(ctx,edits[0],self.store.directory/'backups')

    def test_edit_after_external_change_rejected(self):
        ctx,_=self.context();edit=parse_edits(ctx,block('paper.md','new'))[0]
        self.file.write_text('other writer')
        with self.assertRaises(BrainError):apply_edit(ctx,edit,self.store.directory/'backups')
        self.assertEqual(self.file.read_text(),'other writer')

    def test_no_unknown_file_and_invalid_schema(self):
        ctx,_=self.context()
        for response in [block('other.txt','new'),block('../outside.txt','new'),block('paper.md',''),block('paper.md','new')+'\n'+block('paper.md','another'),'```tongyu_files\n{"edits":[{"path":"paper.md","content":"a","shell":"cmd"}]}\n```']:
            with self.subTest(response=response),self.assertRaises(BrainError):parse_edits(ctx,response)
        self.assertEqual(parse_edits(ctx,'仅分析'),[])
        self.assertEqual(self.file.read_text(encoding='utf-8'),'原标题\n样本为 10。\n')

    def test_no_write_without_edit_mode_and_json_validation(self):
        ctx,_=self.context(False)
        with self.assertRaises(BrainError):apply_edit(ctx,Edit(ctx.files[0],'new'),self.store.directory/'backups')
        (self.root/'a.json').write_text('{}');ctx,_=self.context(paths=['a.json'])
        with self.assertRaises(BrainError):parse_edits(ctx,block('a.json','not json'))

    def test_utf8_bom_crlf_preserved(self):
        self.file.write_bytes(b'\xef\xbb\xbfabc\r\n')
        ctx,_=self.context();edit=parse_edits(ctx,block('paper.md','new\n'))[0]
        apply_edit(ctx,edit,self.store.directory/'backups');self.assertEqual(self.file.read_bytes(),b'\xef\xbb\xbfnew\r\n')

    def test_create_new_without_overwrite(self):
        ctx,_=self.context(False,[]);p=self.root/'report.md';save_new(ctx,p,'报告正文')
        self.assertEqual(p.read_text(encoding='utf-8'),'报告正文')
        with self.assertRaises(BrainError):save_new(ctx,p,'overwrite')
        with self.assertRaises(BrainError):save_new(ctx,self.base/'outside.txt','new')
        with self.assertRaises(BrainError):save_new(ctx,self.root/'run.exe','new')

    @unittest.skipUnless(importlib.util.find_spec('docx'),'optional Word parser not installed')
    def test_word_extract_and_new_word_preserves_source(self):
        from docx import Document
        d=Document();d.add_paragraph('original word paragraph');table=d.add_table(rows=1,cols=1);table.cell(0,0).text='table evidence';path=self.root/'source.docx';d.save(path)
        original=path.read_bytes();ctx,wire=self.context(paths=['source.docx']);self.assertIn('original word paragraph',wire);self.assertIn('table evidence',wire);self.assertFalse(ctx.files[0].editable)
        with self.assertRaises(BrainError):parse_edits(ctx,block('source.docx','bad'))
        new=self.root/'report.docx';save_new(ctx,new,'new paragraph');self.assertEqual(Document(new).paragraphs[0].text,'new paragraph');self.assertEqual(path.read_bytes(),original)

    @unittest.skipUnless(importlib.util.find_spec('openpyxl'),'optional Excel parser not installed')
    def test_excel_extract_values_and_formulas(self):
        from openpyxl import Workbook
        wb=Workbook();ws=wb.active;ws.append(['name','value','formula']);ws.append(['sample',10,'=B2*2']);path=self.root/'data.xlsx';wb.save(path)
        ctx,wire=self.context(paths=['data.xlsx']);self.assertIn('sample',wire);self.assertIn('=B2*2',wire);self.assertFalse(ctx.files[0].editable)

    @unittest.skipUnless(importlib.util.find_spec('pptx'),'optional PPT parser not installed')
    def test_ppt_extract(self):
        from pptx import Presentation
        p=Presentation();slide=p.slides.add_slide(p.slide_layouts[0]);slide.shapes.title.text='Presentation evidence';path=self.root/'slides.pptx';p.save(path)
        ctx,wire=self.context(paths=['slides.pptx']);self.assertIn('Presentation evidence',wire);self.assertFalse(ctx.files[0].editable)

    @unittest.skipUnless(importlib.util.find_spec('pypdf'),'optional PDF parser not installed')
    def test_pdf_no_text_rejected(self):
        from pypdf import PdfWriter
        w=PdfWriter();w.add_blank_page(width=100,height=100);p=self.root/'scan.pdf';w.write(p)
        with self.assertRaises(BrainError):self.context(paths=['scan.pdf'])

    def test_real_api_adapter_carries_context_and_team(self):
        ctx,wire=self.context();requests=[]
        def handle(req):
            requests.append(req);return httpx.Response(202,json={'task_id':'c'*32})
        api=BrainAPI('https://brain.example:58043',httpx.MockTransport(handle));self.addCleanup(api.close);api.token='test-token'
        tid=api.create_job(wire,team_id='literature-expert')
        req=requests[0];data=json.loads(req.content);self.assertEqual(data['team_id'],'literature-expert');self.assertIn('样本为 10',data['instruction']);self.assertEqual(tid,'c'*32);self.assertEqual(req.headers['Authorization'],'Bearer test-token')
        self.assertEqual(self.file.read_text(encoding='utf-8'),'原标题\n样本为 10。\n')

if __name__=='__main__':unittest.main()
