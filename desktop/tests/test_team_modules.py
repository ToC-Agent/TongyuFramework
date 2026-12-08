import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import Mock, patch
from tongyu_desktop.api import BrainError
from tongyu_desktop.client import DesktopClient
from tongyu_desktop.connection import ConnectionSettings
from tongyu_desktop.workflow import Workflow
from tongyu_desktop.executor import ApprovedRead, run_device_check, MAX_BYTES


class TeamTests(unittest.TestCase):
    def test_offline_login_chat_history_and_no_network(self):
        d = DesktopClient()
        with patch('tongyu_desktop.client.Tunnel') as tunnel, patch('tongyu_desktop.client.save_preferences') as prefs:
            d.connect(ConnectionSettings(mode='demo'), '', '', '')
            tunnel.assert_not_called(); prefs.assert_not_called()
            sid = d.api.create_session('offline')
            chunks = []
            self.assertTrue(d.api.stream(sid, 'FIRST', chunks.append)['complete'])
            self.assertIn('FIRST', d.api.stream(sid, 'SECOND', lambda _:None)['answer'])
            self.assertEqual(d.api.history(sid)['turns'], 2)
            d.logout(); self.assertIsNone(d.api); prefs.assert_not_called()

    def test_workflow_offline_success_cancel_and_recent(self):
        d = DesktopClient(); d.connect(ConnectionSettings(mode='demo'), '', '', '')
        w = Workflow(d.api); tid = w.submit('test'); states = []
        self.assertEqual(w.wait(tid, lambda t: states.append(t['status']), interval=.001)['status'], 'succeeded')
        self.assertEqual(states, ['running', 'succeeded'])
        other = w.submit('cancel'); self.assertTrue(w.cancel(other)['cancelled'])
        self.assertEqual(w.inspect(other)['status'], 'cancelled'); self.assertEqual(w.recent()[0]['id'], other)
        d.disconnect()

    def test_workflow_wait_timeout_no_automatic_cancel(self):
        api = Mock(); api.task.return_value = {'status':'running'}; w = Workflow(api)
        with self.assertRaises(BrainError): w.wait('a'*32, timeout=0)
        api.cancel_task.assert_not_called(); api.create_task.assert_not_called()

    def test_workflow_unknown_status(self):
        api = Mock(); api.task.return_value = {'status':'unknown'}
        with self.assertRaises(BrainError): Workflow(api).inspect('a'*32)

    def test_read_one_exact_approved_command(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / 'sample.txt'; f.write_text('Tongyu 测试', encoding='utf-8')
            a = ApprovedRead(f); event = {'type':'command', 'command_id':uuid.uuid4().hex, **a.command}
            self.assertFalse(a.execute({**event, 'path':'../secret.txt'})['ok'])
            self.assertFalse(a.execute({**event, 'tool':'shell'})['ok'])
            self.assertFalse(a.execute({**event, 'workspace_id':'wrong'})['ok'])
            self.assertEqual(a.execute(event)['output'], 'Tongyu 测试')
            self.assertFalse(a.execute(event)['ok'])

    def test_file_type_and_size_limit(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / 'huge.txt'; f.write_bytes(b'x' * (MAX_BYTES + 1))
            with self.assertRaises(BrainError): ApprovedRead(f)
            f = Path(d) / 'secret.env'; f.write_text('mock')
            with self.assertRaises(BrainError): ApprovedRead(f)
            with self.assertRaises(BrainError): ApprovedRead(Path(d))

    def test_invalid_utf8(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / 'bad.txt'; f.write_bytes(b'\xff\xff')
            with self.assertRaises(BrainError): ApprovedRead(f).read()

    def test_symlink_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / 'data.txt'; f.write_text('mock'); link = Path(d) / 'link.txt'
            try: link.symlink_to(f)
            except (OSError, NotImplementedError): self.skipTest('No symlink privilege on this machine')
            with self.assertRaises(BrainError): ApprovedRead(link)

    def test_demo_file_no_cloud(self):
        d = DesktopClient(); d.connect(ConnectionSettings(mode='demo'), '', '', '')
        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / 'test.txt'; f.write_text('demo', encoding='utf-8')
            r = run_device_check(d.api, f)
            self.assertEqual(r['mode'], 'demo'); self.assertEqual(r['output'], 'demo'); self.assertIsNone(r['device_id'])
        d.disconnect()
