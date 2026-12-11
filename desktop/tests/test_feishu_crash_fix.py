"""Authorization lifecycle regressions, without native Qt or real OAuth."""
import ast
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from tongyu_desktop import auth_session as a
from tongyu_desktop.feishu_setup import SetupCancelled

APP = 'https://open.feishu.cn/page/cli?user_code=secret-test'
OAUTH = 'https://accounts.feishu.cn/oauth/v1/device/verify?user_code=secret-test'


def load_class_methods(file, classname, names, ns):
    path = Path(__file__).resolve().parents[1] / 'tongyu_desktop' / file
    cls = next(n for n in ast.parse(path.read_text(encoding='utf-8')).body
               if isinstance(n, ast.ClassDef) and n.name == classname)
    methods = [n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name in names]
    exec(compile(ast.Module(body=methods, type_ignores=[]), str(path), 'exec'), ns)
    return ns


class AuthSessionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        p = patch.object(a, 'config_path', return_value=self.root / 'desktop.json')
        p.start(); self.addCleanup(p.stop)

    def test_worker_queue_has_no_qt_reference(self):
        s = a.AuthSession()
        main = threading.get_ident()
        def connect(config_dir, cancel, progress):
            self.assertNotEqual(threading.get_ident(), main)
            self.assertIs(progress.__self__, s)
            progress('请在浏览器创建或选择飞书应用。', APP)
            progress('请在飞书网页确认个人授权。', OAUTH)
            return {'id':'test', 'name':'test'}
        with patch.object(a, 'connect_account', side_effect=connect), ThreadPoolExecutor(1) as pool:
            self.assertEqual(pool.submit(s.run, self.root).result()['id'], 'test')
        self.assertEqual([url for _, url in s.drain()], [APP, OAUTH])
        log = (self.root/'logs'/'feishu-connect.log').read_text()
        self.assertIn('worker_start', log); self.assertIn('identity_verified', log)
        self.assertNotIn('secret-test', log); self.assertNotIn('https://', log)

    def test_cancel_ignores_queued_and_late_urls(self):
        s = a.AuthSession(); s.progress('pending', APP)
        s.request_cancel(); s.progress('late', OAUTH)
        self.assertEqual(list(s.drain()), [])
        with patch.object(a, 'connect_account', return_value={'id':'test'}):
            with self.assertRaises(SetupCancelled): s.run(self.root)

    def test_worker_error_is_recorded_without_secrets(self):
        s = a.AuthSession()
        with patch.object(a, 'connect_account', side_effect=RuntimeError('secret-value')):
            with self.assertRaises(RuntimeError): s.run(self.root)
        log = (self.root/'logs'/'feishu-connect.log').read_text()
        self.assertIn('worker_failed RuntimeError', log); self.assertNotIn('secret-value', log)

    def test_windows_browser_launch_no_qt(self):
        with patch.object(a.os, 'name', 'nt'), patch.object(a.os, 'startfile', create=True) as start, patch.object(a, 'auth_log'):
            self.assertTrue(a.open_authorization_browser(APP))
            start.assert_called_once_with(APP)
            self.assertFalse(a.open_authorization_browser('https://evil.example/page/cli?code=abc'))
            self.assertEqual(start.call_count, 1)
            start.side_effect = OSError('no browser')
            self.assertFalse(a.open_authorization_browser(OAUTH))


class StatusTests(unittest.TestCase):
    def setUp(self):
        self.open = Mock(return_value=True)
        self.ns = load_class_methods('connector_ui.py', 'AuthStatus',
            {'drain','open_url','request_cancel','finish'},
            {'open_authorization_browser':self.open, 'auth_log':Mock()})
        self.s = a.AuthSession()
        self.ui = SimpleNamespace(session=self.s, done=False, url=None, message=Mock(), open_button=Mock(),copy=Mock(),cancel_button=Mock(),timer=Mock(),panel=Mock(),bar=Mock())
        self.ui.open_url = lambda: self.ns['open_url'](self.ui)
        self.addCleanup(patch.stopall)
        patch.object(a,'auth_log').start()

    def test_status_opens_link_once_and_manual_retry(self):
        self.s.progress('app',APP); self.s.progress('app',APP)
        self.ns['drain'](self.ui); self.open.assert_called_once_with(APP)
        self.ui.open_url(); self.assertEqual(self.open.call_count,2)
        self.s.progress('oauth',OAUTH); self.ns['drain'](self.ui)
        self.open.assert_called_with(OAUTH)

    def test_cancel_and_finish_idempotent(self):
        self.s.progress('app',APP); self.ns['request_cancel'](self.ui)
        self.ns['drain'](self.ui); self.open.assert_not_called()
        self.ns['finish'](self.ui); self.ns['finish'](self.ui)
        self.ui.timer.stop.assert_called_once(); self.ui.panel.deleteLater.assert_called_once()
        self.ui.bar.removeWidget.assert_called_once_with(self.ui.panel)

    def test_browser_failure_leaves_manual_controls(self):
        self.open.return_value=False; self.s.progress('app',APP); self.ns['drain'](self.ui)
        self.ui.open_button.setEnabled.assert_called_with(True)
        self.ui.copy.setEnabled.assert_called_with(True)
        self.assertIn('复制链接',self.ui.message.setText.call_args.args[0])

    def test_connect_passes_only_session_to_worker(self):
        session=Mock(); session.cancel.is_set.return_value=False
        status=SimpleNamespace(session=session,finish=Mock())
        question=Mock(return_value=1)
        owner=SimpleNamespace(busy=False,poll_inflight=False,logged_in=True,
            _composer_connectors={'feishu.cli':{'status':'approval_required'}},
            workspace=SimpleNamespace(store=SimpleNamespace(directory=Path('test'))),
            submit=Mock(),statusBar=Mock())
        ui=SimpleNamespace(owner=owner,auth_status=None,bound_feishu=None,
            active=lambda:False,update_connector_card=Mock())
        ns=load_class_methods('project_ui.py','ProjectUI',{'connect_feishu','finish_auth'},
            {'AuthStatus':Mock(return_value=status),'QMessageBox':SimpleNamespace(question=question),
             'YES':1,'NO':2,'auth_log':Mock()})
        ns['connect_feishu'](ui,False)
        callback=owner.submit.call_args.args[1]
        self.assertIn(session,[c.cell_contents for c in callback.__closure__])
        self.assertNotIn(status,[c.cell_contents for c in callback.__closure__])
        callback();session.run.assert_called_once_with(Path('test')/'feishu-cli')
        self.assertFalse(ns['finish_auth'](ui));status.finish.assert_called_once()

if __name__=='__main__': unittest.main()
