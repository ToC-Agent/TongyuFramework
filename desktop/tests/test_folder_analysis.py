import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from dataclasses import replace

from tongyu_desktop.api import BrainError
from tongyu_desktop.workspace import (make_folder_context, scan_folder, MAX_CONTEXT,
    display_instruction, parse_edits, apply_edit, Edit, MAX_AUTO_FILES, MAX_TEXT_BYTES)
from tongyu_desktop.window_geometry import fit_window


class FolderTests(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup)
        self.root=Path(t.name)/'project';self.root.mkdir()
        self.group=dict(id='a'*32,name='project',root=str(self.root))

    def put(self,rel,content):
        p=self.root/rel;p.parent.mkdir(parents=True,exist_ok=True)
        p.write_text(content,encoding='utf-8');return p

    def test_recursive_real_source_contents_without_manual_selection(self):
        self.put('README.md','UNIQUE_README_DATA')
        self.put('src/train.py','UNIQUE_TRAIN_CODE = 79362')
        self.put('src/model.py','UNIQUE_MODEL_CODE = 13573')
        ctx,wire=make_folder_context(self.group,'分析这个文件夹的代码')
        self.assertEqual(ctx.coverage['eligible'],3)
        self.assertEqual(ctx.coverage['complete_files'],3)
        self.assertEqual(ctx.coverage['not_included'],0)
        for v in ('UNIQUE_README_DATA','UNIQUE_TRAIN_CODE = 79362','UNIQUE_MODEL_CODE = 13573','src/train.py'):
            self.assertIn(v,wire)
        self.assertNotIn(str(self.root),wire)
        self.assertLessEqual(len(wire),MAX_CONTEXT)

    def test_skip_dependencies_hidden_keys_and_binaries(self):
        self.put('main.py','APP_VISIBLE')
        for p in ['.env','.git/config','venv/code.py','node_modules/code.js','dataset/train.py','weights/model.py','secrets.json','api_key.txt','private_key.json','id_rsa.txt','credentials.yaml','debug.log','a.bin']:
            self.put(p,'PRIVATE_SENTINEL')
        ctx,wire=make_folder_context(self.group,'分析代码')
        self.assertEqual([f.path for f in ctx.files],['main.py'])
        self.assertNotIn('PRIVATE_SENTINEL',wire)
        self.assertGreaterEqual(ctx.coverage['skipped_entries']['excluded'],10)

    def test_refuse_empty_or_unreadable_folder(self):
        with self.assertRaises(BrainError):make_folder_context(self.group,'分析代码')
        self.put('main.py','   ')
        (self.root/'bad.py').write_bytes(b'\xff\xff')
        with self.assertRaises(BrainError):make_folder_context(self.group,'分析代码')

    def test_bad_file_not_prevent_valid_file(self):
        (self.root/'bad.py').write_bytes(b'\xff\xff')
        self.put('main.py','GOOD_DATA')
        ctx,wire=make_folder_context(self.group,'分析代码')
        self.assertIn('GOOD_DATA',wire);self.assertEqual(ctx.coverage['unreadable'],1)
        self.assertEqual(ctx.coverage['not_included'],1)

    def test_large_folder_marks_excerpts_and_omissions(self):
        for i in range(35): self.put(f'src/file_{i:02}.py','\\\"\n中'*4000)
        self.put('main.py','ENTRYPOINT = True')
        ctx,wire=make_folder_context(self.group,'分析项目代码')
        self.assertLessEqual(len(wire),MAX_CONTEXT)
        self.assertLessEqual(len(ctx.files),MAX_AUTO_FILES)
        self.assertEqual(ctx.coverage['eligible'],36)
        self.assertEqual(ctx.coverage['not_included']+len(ctx.files),36)
        self.assertGreater(ctx.coverage['excerpt_files'],0)
        self.assertIn('ENTRYPOINT = True',wire)
        self.assertIn('"complete":false',wire)
        self.assertTrue(all(not f.editable for f in ctx.files if not f.complete))

    def test_large_text_prefix_is_not_editable(self):
        self.put('train.py','中'*MAX_TEXT_BYTES+'END_OF_FILE')
        ctx,wire=make_folder_context(self.group,'修改train.py',edit=True)
        self.assertFalse(ctx.files[0].complete);self.assertFalse(ctx.files[0].editable)
        self.assertNotIn('END_OF_FILE',wire)
        answer='```tongyu_files\n'+json.dumps({'edits':[{'path':'train.py','content':'overwrite'}]})+'\n```'
        with self.assertRaises(BrainError):parse_edits(ctx,answer)
        with self.assertRaises(BrainError):apply_edit(ctx,Edit(ctx.files[0],'overwrite'),self.root/'backups')

    def test_link_outside_not_read(self):
        outside=self.root.parent/'outside';outside.mkdir();(outside/'x.py').write_text('OUTSIDE_SECRET')
        try:(self.root/'link').symlink_to(outside,target_is_directory=True)
        except (OSError,NotImplementedError):self.skipTest('symlink unavailable')
        self.put('a.py','valid')
        ctx,wire=make_folder_context(self.group,'分析代码')
        self.assertNotIn('OUTSIDE_SECRET',wire)
        self.assertEqual(ctx.coverage['eligible'],1)

    def test_scan_limit_disclosed(self):
        for i in range(6):self.put(f'{i}.py','data')
        with patch('tongyu_desktop.workspace.MAX_SCAN_ENTRIES',3):
            ctx,wire=make_folder_context(self.group,'分析代码')
        self.assertTrue(ctx.coverage['scan_limited']);self.assertIn('"scan_limited":true',wire)

    def test_task_title_strips_protocol_even_with_skill(self):
        self.put('main.py','SECRET_LONG_CODE')
        ctx,wire=make_folder_context(self.group,'请分析代码')
        self.assertEqual(display_instruction(wire+'\n\n[Selected skill]\nreview'),'请分析代码')
        self.assertEqual(display_instruction('ordinary task'),'ordinary task')

    def test_edit_mode_keeps_eight_files_limit(self):
        for i in range(12):self.put(f'{i}.py','a=1')
        ctx,wire=make_folder_context(self.group,'修改代码',edit=True)
        self.assertEqual(len(ctx.files),8)
        self.assertEqual(ctx.coverage['not_included'],4)


class GeometryTests(unittest.TestCase):
    def test_fit_small_high_dpi_screen_and_secondary_monitor(self):
        for bounds in [(0,0,1280,680),(-1920,40,1366,728),(1600,-900,1920,1040),(0,0,1920,1040)]:
            x,y,w,h=fit_window(bounds,(16,40))
            left,top,ww,hh=bounds
            self.assertGreaterEqual(x,left);self.assertGreaterEqual(y,top)
            self.assertLessEqual(x+w+16,left+ww);self.assertLessEqual(y+h+40,top+hh)
            self.assertGreater(w,0);self.assertGreater(h,0)

    def test_uses_real_frame_dimensions(self):
        x,y,w,h=fit_window((0,50,1200,800),(28,65))
        self.assertGreaterEqual(y,50);self.assertLessEqual(y+h+65,850)
        self.assertLessEqual(x+w+28,1200)


if __name__=='__main__':unittest.main()
