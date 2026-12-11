import hashlib
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch, Mock
import sys
import zipfile
import httpx
from tongyu_desktop import native_feishu as n, feishu_setup as s, feishu_cli as c
from tongyu_desktop.api import BrainError


class NativeTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.base=Path(self.tmp.name); self.cancel=threading.Event(); self.progress=Mock()
        for obj, key, value in [(n,'config_path',self.base/'desktop.json'),(n,'architecture','x64'),(n,'is_windows',True)]:
            p=patch.object(obj,key,return_value=value);p.start();self.addCleanup(p.stop)
        self.archive=self.base/n.asset_name('x64')
        self.make_zip(self.archive)
        self.data=self.archive.read_bytes()
        self.hash=hashlib.sha256(self.data).hexdigest()
        self.checksums=(self.hash+'  '+self.archive.name+'\n').encode()

    def make_zip(self,p,extra=None,duplicate=False,not_pe=False):
        with zipfile.ZipFile(p,'w') as z:
            z.writestr('lark-cli.exe',b'BAD' if not_pe else b'MZ'+b'fake binary')
            z.writestr('LICENSE',b'MIT')
            if extra:z.writestr(extra,b'bad')
            if duplicate:z.writestr('other/lark-cli.exe',b'MZduplicate')

    def fetch(self,name,dest,*args):
        dest.write_bytes(self.checksums if name=='checksums.txt' else self.data)

    def test_install_then_reuse_without_npm(self):
        with patch.object(n,'_download',side_effect=self.fetch) as dl,patch.object(n,'_version') as ver:
            exe=n.ensure_native(self.cancel,self.progress)
            self.assertEqual(exe.read_bytes(),b'MZfake binary')
            self.assertEqual(n.ensure_native(self.cancel,self.progress),exe)
            self.assertEqual(dl.call_count,2);self.assertEqual(ver.call_count,2)
        self.assertEqual(n.installed_native(),exe)
        with patch.object(c,'is_windows',return_value=True),patch.object(c,'installed_native',return_value=exe),patch.object(c.shutil,'which',side_effect=AssertionError('external executable lookup')):
            self.assertEqual(c.cli_prefix(),[str(exe)])
        self.assertFalse(any(n.native_dir('x64').parent.glob('.lark-install-*')))

    def test_reject_checksum_mismatch(self):
        self.checksums=('0'*64+'  '+self.archive.name+'\n').encode()
        with patch.object(n,'_download',side_effect=self.fetch),patch.object(n,'_version') as ver:
            with self.assertRaisesRegex(BrainError,'SHA-256'):n.ensure_native(self.cancel,self.progress)
            ver.assert_not_called()
        self.assertIsNone(n.installed_native())

    def test_cancelled_download_not_published(self):
        def fetch(*args):self.fetch(*args);self.cancel.set()
        with patch.object(n,'_download',side_effect=fetch),patch.object(n,'_version') as ver:
            with self.assertRaises(s.SetupCancelled):n.ensure_native(self.cancel,self.progress)
            ver.assert_not_called()
        self.assertIsNone(n.installed_native())

    def test_offline_release_import(self):
        folder=n.import_dir();folder.mkdir(parents=True)
        (folder/'checksums.txt').write_bytes(self.checksums);(folder/self.archive.name).write_bytes(self.data)
        with patch.object(n,'_download',side_effect=AssertionError('must be offline')),patch.object(n,'_version'):
            self.assertTrue(n.ensure_native(self.cancel,self.progress).is_file())

    def test_no_publish_on_version_failure(self):
        with patch.object(n,'_download',side_effect=self.fetch),patch.object(n,'_version',side_effect=BrainError('bad version')):
            with self.assertRaisesRegex(BrainError,'bad version'):n.ensure_native(self.cancel,self.progress)
        self.assertIsNone(n.installed_native())

    def test_reject_modified_cached_binary(self):
        with patch.object(n,'_download',side_effect=self.fetch),patch.object(n,'_version'):
            exe=n.ensure_native(self.cancel,self.progress)
            exe.write_bytes(b'MZ modified')
            self.assertIsNone(n.installed_native())
            self.assertEqual(n.ensure_native(self.cancel,self.progress).read_bytes(),b'MZfake binary')

    def test_archive_traversal_duplicate_and_non_pe_rejected(self):
        for kwargs in ({'extra':'../evil.exe'},{'extra':'evil:stream'},{'duplicate':True},{'not_pe':True}):
            self.make_zip(self.archive,**kwargs)
            target=self.base/'out.exe';target.unlink(missing_ok=True)
            with self.assertRaises(BrainError):n._extract(self.archive,target,self.cancel)
        self.assertFalse((self.base.parent/'evil.exe').exists())

    def test_checksum_manifest_requires_exact_filename_and_single_match(self):
        self.assertEqual(n.expected_hash(self.checksums,self.archive.name),self.hash)
        self.assertEqual(n.expected_hash((self.hash+' *'+self.archive.name+'\n').encode(),self.archive.name),self.hash)
        for bad in (b'bad',self.checksums*2,self.checksums.replace(b'amd64',b'arm64')):
            with self.assertRaises(BrainError):n.expected_hash(bad,self.archive.name)

    def test_download_real_stream_and_allowed_redirect(self):
        hits=[]
        def response(req):
            hits.append(req.url.host)
            if req.url.host=='github.com':return httpx.Response(302,headers={'location':'https://release-assets.githubusercontent.com/example?signature=test'})
            return httpx.Response(200,content=self.data)
        client=httpx.Client(transport=httpx.MockTransport(response))
        dest=self.base/'download.zip'
        with patch.object(n.httpx,'Client',return_value=client):n._download(self.archive.name,dest,n.MAX_ZIP,self.cancel,self.progress,'下载',20)
        self.assertEqual(hits,['github.com','release-assets.githubusercontent.com']);self.assertEqual(dest.read_bytes(),self.data)
        self.assertTrue(any('MB' in call.args[0] for call in self.progress.call_args_list))

    def test_unsafe_redirect_rejected(self):
        for loc in ('https://github.com.evil.test/a','http://github.com/a','https://github.com@evil.test/a'):
            client=httpx.Client(transport=httpx.MockTransport(lambda req:httpx.Response(302,headers={'location':loc})))
            with patch.object(n.httpx,'Client',return_value=client):
                with self.assertRaisesRegex(BrainError,'非受信任'):n._download('checksums.txt',self.base/'dl',n.MAX_CHECKSUMS,self.cancel,self.progress,'下载',20)

    def test_network_error_has_stage_and_no_url(self):
        def response(req):raise httpx.ConnectTimeout('secret-proxy-url')
        client=httpx.Client(transport=httpx.MockTransport(response))
        with patch.object(n.httpx,'Client',return_value=client):
            with self.assertRaisesRegex(BrainError,'清单下载失败：ConnectTimeout') as e:n._download('checksums.txt',self.base/'dl',n.MAX_CHECKSUMS,self.cancel,self.progress,'飞书校验清单下载',20)
        self.assertNotIn('secret-proxy-url',str(e.exception))

    def test_quick_process_link_detected_before_exit(self):
        url='https://open.feishu.cn/page/cli?user_code=test'
        seen=[]
        code,_,_=s.run_process([sys.executable,'-c','print('+repr(url)+')'],self.base,self.cancel,4,seen.append)
        self.assertEqual(code,0);self.assertEqual(seen,[url])

    def test_windows_setup_calls_native_only(self):
        with patch.object(s,'is_windows',return_value=True),patch.object(s,'ensure_native',return_value=self.base/'lark-cli.exe'),patch.object(s,'npm_prefix',side_effect=AssertionError('npm invoked')):
            self.assertEqual(s.ensure_cli(self.base,self.cancel,self.progress),[str(self.base/'lark-cli.exe')])

if __name__=='__main__':unittest.main()
