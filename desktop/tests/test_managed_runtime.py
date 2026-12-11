import hashlib
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch, Mock
import zipfile
import httpx
from tongyu_desktop.api import BrainError
from tongyu_desktop import managed_runtime as r, feishu_setup as s, feishu_cli as c

class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.base=Path(self.tmp.name);self.cancel=threading.Event();self.progress=Mock()
        for obj,key,val in [(r,'config_path',self.base/'desktop.json'),(r,'is_windows',True),(r,'architecture','x64')]:
            p=patch.object(obj,key,return_value=val);p.start();self.addCleanup(p.stop)
    def make_archive(self,path,extra=None):
        name=r.runtime_name('x64')
        with zipfile.ZipFile(path,'w') as z:
            z.writestr(name+'/node.exe',b'fake node');z.writestr(name+'/node_modules/npm/bin/npm-cli.js',b'fake npm')
            if extra:z.writestr(extra,b'bad')
    def fake_fetch(self,url,path,expected,cancel,progress):
        self.assertTrue(url.startswith('https://nodejs.org/dist/'));self.assertEqual(expected,r.NODE_HASHES['x64']);self.make_archive(path)
    def test_no_system_node_install_and_reuse(self):
        with patch.object(r,'_fetch',side_effect=self.fake_fetch) as fetch,patch.object(r,'_verify') as verify:
            first=r.ensure_node(self.cancel,self.progress);second=r.ensure_node(self.cancel,self.progress)
        self.assertEqual(first,second);self.assertEqual(fetch.call_count,1);self.assertEqual(verify.call_count,2)
        self.assertEqual(r.installed_node(),first[0]);self.assertTrue(first[1].is_file())
        self.assertEqual(list(r.runtime_root().glob('.node-install-*')),[])
    def test_hash_failure_no_install(self):
        with patch.object(r,'_fetch',side_effect=BrainError('checksum mismatch')),patch.object(r,'_verify') as verify:
            with self.assertRaisesRegex(BrainError,'checksum'):r.ensure_node(self.cancel,self.progress)
        self.assertIsNone(r.installed_node());verify.assert_not_called();self.assertEqual(list(r.runtime_root().iterdir()),[])
    def test_fallback_network_only(self):
        def fetch(url,path,expected,cancel,progress):
            if url.startswith(r.DOWNLOAD_HOSTS[0]):raise httpx.ConnectError('test')
            self.assertTrue(url.startswith(r.DOWNLOAD_HOSTS[1]));self.make_archive(path)
        with patch.object(r,'_fetch',side_effect=fetch) as f,patch.object(r,'_verify'):
            r.ensure_node(self.cancel,self.progress)
        self.assertEqual(f.call_count,2)
    def test_zip_traversal_rejected(self):
        for name in ['../escape.exe',r.runtime_name('x64')+'/../bad.exe',r.runtime_name('x64')+'/evil:stream',r.runtime_name('x64')+'\\evil.exe']:
            archive=self.base/'bad.zip';self.make_archive(archive,name)
            with self.assertRaises(BrainError):r._unpack(archive,self.base/'staging',r.runtime_name('x64'),self.cancel)
        self.assertFalse((self.base/'escape.exe').exists())
    def test_cancel_does_not_publish_partial_runtime(self):
        def fetch(*args):self.fake_fetch(*args);self.cancel.set()
        with patch.object(r,'_fetch',side_effect=fetch),patch.object(r,'_verify'):
            with self.assertRaises(s.SetupCancelled):r.ensure_node(self.cancel,self.progress)
        self.assertIsNone(r.installed_node());self.assertEqual(list(r.runtime_root().iterdir()),[])
    def test_isolated_env_no_global_mutation(self):
        with patch.object(r,'_fetch',side_effect=self.fake_fetch),patch.object(r,'_verify'):
            node,_=r.ensure_node(self.cancel,self.progress)
        original={'PATH':'system','NPM_CONFIG_USERCONFIG':'bad','npm_config_cache':'bad','NODE_OPTIONS':'--require evil','NPM_TOKEN':'SECRET','HTTPS_PROXY':'http://proxy:8080'}
        env=r.isolated_environment(original)
        self.assertEqual(env['PATH'].split(os.pathsep)[0],str(node.parent));self.assertNotIn('NODE_OPTIONS',env);self.assertNotIn('NPM_TOKEN',env);self.assertNotIn('npm_config_cache',env)
        self.assertEqual(env['HTTPS_PROXY'],original['HTTPS_PROXY']);self.assertEqual(original['PATH'],'system')
        self.assertTrue(Path(env['NPM_CONFIG_USERCONFIG']).is_file());self.assertEqual(env['NPM_CONFIG_REGISTRY'],'https://registry.npmjs.org/')
    def test_download_checks_actual_hash_and_limits(self):
        payload=b'official archive bytes';expected=hashlib.sha256(payload).hexdigest()
        transport=httpx.MockTransport(lambda req:httpx.Response(200,content=payload))
        client=httpx.Client(transport=transport)
        with patch.object(r.httpx,'Client',return_value=client):r._fetch('https://nodejs.org/test',self.base/'ok.zip',expected,self.cancel,self.progress)
        self.assertEqual((self.base/'ok.zip').read_bytes(),payload)
        client=httpx.Client(transport=transport)
        with patch.object(r.httpx,'Client',return_value=client):
            with self.assertRaisesRegex(BrainError,'SHA-256'):r._fetch('https://nodejs.org/test',self.base/'bad.zip','0'*64,self.cancel,self.progress)
    def test_version_validation_failure_no_publish(self):
        with patch.object(r,'_fetch',side_effect=self.fake_fetch),patch.object(r,'_verify',side_effect=BrainError('bad version')):
            with self.assertRaises(BrainError):r.ensure_node(self.cancel,self.progress)
        self.assertIsNone(r.installed_node())
    def test_npm_uses_managed_node_not_system(self):
        with patch.object(s,'is_windows',return_value=True),patch.object(s,'ensure_node',return_value=(self.base/'node.exe',self.base/'npm-cli.js')) as node,patch.object(s.shutil,'which',side_effect=AssertionError('system PATH lookup')):
            self.assertEqual(s.npm_prefix(self.cancel,self.progress),[str(self.base/'node.exe'),str(self.base/'npm-cli.js')]);node.assert_called_once_with(self.cancel,self.progress)
    def test_install_pipeline_no_system_node(self):
        with patch.object(s,'is_windows',return_value=True),patch.object(s,'ensure_native',return_value=self.base/'lark-cli.exe') as native,patch.object(s,'npm_prefix',side_effect=AssertionError('npm must not run')):
            self.assertEqual(s.ensure_cli(self.base/'profile',self.cancel,self.progress),[str(self.base/'lark-cli.exe')])
            native.assert_called_once_with(self.cancel,self.progress)
    def test_package_wrapper_uses_managed_runtime(self):
        pkg=self.base/'pkg';pkg.mkdir();(pkg/'scripts').mkdir();entry=pkg/'scripts'/'run.js';entry.write_text('fake')
        (pkg/'package.json').write_text(json.dumps({'name':'@larksuite/cli','bin':{'lark-cli':'scripts/run.js'}}))
        with patch.object(c,'is_windows',return_value=True),patch.object(c,'installed_node',return_value=self.base/'private-node.exe'),patch.object(c.shutil,'which',side_effect=AssertionError('system lookup')):
            self.assertEqual(c.package_prefix(pkg),[str(self.base/'private-node.exe'),str(entry)])
    def test_windows_does_not_use_other_apps_cli(self):
        with patch.object(c,'is_windows',return_value=True),patch.object(c,'installed_native',return_value=None),patch.object(c.shutil,'which',side_effect=AssertionError('external CLI lookup')):
            with self.assertRaises(BrainError):c.cli_prefix()

if __name__=='__main__':unittest.main()
