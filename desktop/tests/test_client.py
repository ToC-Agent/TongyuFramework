import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
import httpx
from tongyu_desktop.api import BrainAPI, BrainError
from tongyu_desktop.connection import ConnectionSettings, Tunnel, ConnectionErrorSafe
from tongyu_desktop.settings import Vault, load_preferences, save_preferences, secret_scope
from tongyu_desktop.client import DesktopClient

SID='a'*32
RID='b'*32
AID='c'*32
TOKEN='example-test-token-not-real'


def response_events(events):
    return httpx.Response(200, headers={'content-type':'text/event-stream'}, content=''.join('data: '+json.dumps(e)+'\n\n' for e in events).encode())


def event(kind, **extra):
    return {'request_id':RID, 'session_id':SID, 'type':kind, **extra}


class ApiTests(unittest.TestCase):
    def make(self, stream_events=None):
        self.requests=[]
        def handle(req):
            self.requests.append(req)
            path=req.url.path
            if path=='/api/health':
                return httpx.Response(200,json={'service':'Tongyu Brain','version':'0.3.0','status':'online','authentication':'account_password','model':'mock'})
            if path=='/api/auth/login':
                self.assertEqual(json.loads(req.content),{'username':'owner','password':'test-password'})
                self.assertNotIn('authorization',req.headers)
                return httpx.Response(200,json={'access_token':TOKEN})
            self.assertEqual(req.headers['authorization'],'Bearer '+TOKEN)
            if path=='/api/auth/me':
                return httpx.Response(200,json={'account_id':AID,'username':'owner'})
            if path=='/api/auth/logout':
                return httpx.Response(200,json={'logged_out':True})
            if path=='/api/sessions' and req.method=='POST':
                return httpx.Response(200,json={'session_id':SID})
            if path=='/api/sessions':
                return httpx.Response(200,json={'items':[{'id':SID,'title':'Test'}]})
            if path=='/api/sessions/'+SID:
                return httpx.Response(200,json={'session_id':SID,'messages':[],'turns':0})
            if path=='/api/chat/stream':
                self.assertEqual(json.loads(req.content),{'session_id':SID,'message':'hello'})
                return response_events(stream_events if stream_events is not None else [event('start'),event('delta',text='你好'),event('delta',text='世界'),event('usage',usage={'total_tokens':5}),event('done',finish_reason='stop',history_saved=True)])
            raise AssertionError(path)
        client=BrainAPI('http://127.0.0.1:18760',httpx.MockTransport(handle))
        self.addCleanup(client.close)
        return client

    def test_login_history_and_stream(self):
        c=self.make(); self.assertEqual(c.health()['version'],'0.3.0'); self.assertEqual(c.login('owner','test-password')['account_id'],AID)
        self.assertEqual(c.sessions()[0]['id'],SID); self.assertEqual(c.create_session('Test'),SID); self.assertEqual(c.history(SID)['turns'],0)
        chunks=[]; result=c.stream(SID,'hello',chunks.append)
        self.assertEqual(chunks,['你好','世界']); self.assertTrue(result['complete']); self.assertEqual(result['usage']['total_tokens'],5)
        c.logout(); self.assertEqual(c.token,'')

    def test_resume(self):
        c=self.make(); self.assertEqual(c.resume('OWNER',TOKEN)['account_id'],AID)
        with self.assertRaises(BrainError): c.resume('other',TOKEN)
        self.assertEqual(c.token,'')

    def test_truncated_answer_not_complete(self):
        c=self.make([event('start'),event('delta',text='partial'),event('done',finish_reason='length',history_saved=False)])
        c.resume('owner',TOKEN); self.assertFalse(c.stream(SID,'hello',lambda _:None)['complete'])

    def test_missing_done(self):
        c=self.make([event('start'),event('delta',text='partial')]); c.resume('owner',TOKEN)
        with self.assertRaises(BrainError): c.stream(SID,'hello',lambda _:None)

    def test_wrong_session_or_request_id(self):
        for events in ([event('start'),{**event('delta',text='x'),'session_id':'d'*32}], [event('start'),{**event('delta',text='x'),'request_id':'d'*32}]):
            c=self.make(events); c.resume('owner',TOKEN)
            with self.assertRaises(BrainError): c.stream(SID,'hello',lambda _:None)

    def test_error_after_200(self):
        c=self.make([event('start'),event('error')]); c.resume('owner',TOKEN)
        with self.assertRaises(BrainError): c.stream(SID,'hello',lambda _:None)

    def test_trusted_https_or_loopback_and_no_redirects(self):
        for url in ('http://example.com','http://localhost:18760','https://user@example.com','https://example.com/path','https://example.com?secret=x','http://user@127.0.0.1:18760','http://127.0.0.1:18760/other'):
            with self.assertRaises(BrainError): BrainAPI(url)
        secure=BrainAPI('https://brain.example.test'); self.addCleanup(secure.close); self.assertEqual(secure.websocket_origin,'wss://brain.example.test')
        t=Tunnel(ConnectionSettings(mode='https',brain_url='https://brain.example.test')); self.assertEqual(t.open(),'https://brain.example.test'); t.close()
        c=BrainAPI('http://127.0.0.1:18760',httpx.MockTransport(lambda r:httpx.Response(302,headers={'location':'http://example.com'})))
        self.addCleanup(c.close)
        with self.assertRaises(BrainError): c.health()


class ConnectionTests(unittest.TestCase):
    def test_existing_forward_mode(self):
        t=Tunnel(ConnectionSettings(mode='forwarded')); self.assertEqual(t.open(),'http://127.0.0.1:18760'); t.close()

    def test_no_unknown_host_file(self):
        with self.assertRaises(ConnectionErrorSafe): ConnectionSettings(host='example.invalid',ssh_user='test',known_hosts='missing-test-known-hosts').validate()

    def test_preferences_no_secrets_and_scope(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'preferences.json'; settings=ConnectionSettings(host='example.invalid',ssh_user='test')
            save_preferences(settings,'owner',True,p)
            self.assertEqual(load_preferences(p),(settings,'owner',True)); self.assertNotIn('password',p.read_text())
            self.assertNotEqual(secret_scope(settings,'owner'),secret_scope(settings,'other'))
            with self.assertRaises(ValueError): secret_scope(ConnectionSettings(mode='forwarded'),'owner')

    def test_forwarded_no_vault(self):
        d=DesktopClient()
        with patch('tongyu_desktop.client.BrainAPI') as api, patch('tongyu_desktop.client.Vault') as vault, patch('tongyu_desktop.client.save_preferences'):
            api.return_value.health.return_value={'model':'mock'}; api.return_value.login.return_value={'username':'owner'}; api.return_value.sessions.return_value=[]
            d.connect(ConnectionSettings(mode='forwarded'),'owner','pw','',True)
            vault.assert_not_called(); self.assertFalse(d.remember); d.disconnect()

    def test_invalid_https_origins(self):
        for url in ('https://example.com:bad', 'https://example.com:99999', 'https://example.com:0',
                    'https://exam ple.com', 'https://example.com\\evil', 'https://example.com\n'):
            with self.assertRaises(ConnectionErrorSafe):
                ConnectionSettings(mode='https', brain_url=url).validate()

    def test_expired_token_cleared_for_requests_and_streams(self):
        for streamed in (False, True):
            calls=[]
            def handle(request):
                calls.append(request.url.path)
                if request.url.path=='/api/health':
                    return httpx.Response(200,json={'service':'Tongyu Brain','status':'online','authentication':'account_password'})
                if request.url.path=='/api/auth/me':
                    return httpx.Response(200,json={'username':'owner','account_id':AID})
                if request.url.path=='/api/sessions':
                    return httpx.Response(200,json={'items':[]})
                return httpx.Response(401,json={'detail':'Unauthorized'})
            api=BrainAPI('https://brain.example.test',httpx.MockTransport(handle))
            client=DesktopClient()
            with patch('tongyu_desktop.client.BrainAPI',return_value=api), patch('tongyu_desktop.client.Vault') as vault, patch('tongyu_desktop.client.save_preferences') as prefs:
                vault.return_value.read.return_value=TOKEN
                client.connect(ConnectionSettings(mode='https',brain_url='https://brain.example.test'),'owner','','',remember=True,automatic=True)
                with self.assertRaisesRegex(BrainError,'401'):
                    if streamed:
                        api.stream(SID,'hello',lambda _:None)
                    else:
                        api.task(SID)
                self.assertEqual(api.token,'')
                self.assertIsNone(api.identity)
                self.assertFalse(client.remember)
                vault.return_value.forget.assert_called_once_with(client.scope,kinds=('token',))
                self.assertFalse(prefs.call_args.args[-1])
                self.assertEqual(calls.count('/api/chat/stream' if streamed else '/api/tasks/'+SID),1)
            client.disconnect()

    def test_transport_error_keeps_credentials_and_does_not_retry(self):
        calls=[]
        def handle(request):
            calls.append(request.url.path)
            raise httpx.ConnectError('private network error',request=request)
        api=BrainAPI('https://brain.example.test',httpx.MockTransport(handle))
        self.addCleanup(api.close)
        client=DesktopClient(); client.api=api
        api.token=TOKEN; api.identity={'account_id':AID}
        api.http.event_hooks['response'].append(client._on_response)
        with patch('tongyu_desktop.client.Vault') as vault:
            with self.assertRaises(BrainError): api.create_task('test task')
            self.assertEqual(api.token,TOKEN)
            self.assertEqual(len(calls),1)
            vault.assert_not_called()


class NativeVaultTests(unittest.TestCase):
    def backends(self):
        mac = types.ModuleType('keyring.backends.macOS')
        windows = types.ModuleType('keyring.backends.Windows')
        mac.Keyring = Mock()
        windows.WinVaultKeyring = Mock()
        return mac, windows

    def test_native_backend_and_account_scoping(self):
        mac, windows = self.backends()
        for platform, selected, other in (
            ('darwin', mac.Keyring, windows.WinVaultKeyring),
            ('win32', windows.WinVaultKeyring, mac.Keyring),
        ):
            with self.subTest(platform=platform):
                mac.Keyring.reset_mock()
                windows.WinVaultKeyring.reset_mock()
                backend = selected.return_value
                values = {}
                backend.set_password.side_effect = lambda service, user, value: values.__setitem__((service, user), value)
                backend.get_password.side_effect = lambda service, user: values.get((service, user))
                modules = {'keyring.backends.macOS': mac, 'keyring.backends.Windows': windows}
                with patch('tongyu_desktop.settings.sys.platform', platform), patch.dict(sys.modules, modules):
                    vault = Vault()
                    a = secret_scope(ConnectionSettings(mode='https', brain_url='https://brain.example.test'), 'alice')
                    b = secret_scope(ConnectionSettings(mode='https', brain_url='https://brain.example.test'), 'bob')
                    vault.write(a, 'token', TOKEN)
                    self.assertEqual(vault.read(a, 'token'), TOKEN)
                    self.assertEqual(vault.read(b, 'token'), '')
                    self.assertEqual(values, {('Tongyu Desktop token', a): TOKEN})
                    selected.assert_called_once_with()
                    other.assert_not_called()

    def test_unsupported_platform_and_keychain_denial_do_not_fallback(self):
        mac, windows = self.backends()
        modules = {'keyring.backends.macOS': mac, 'keyring.backends.Windows': windows}
        with patch.dict(sys.modules, modules):
            with patch('tongyu_desktop.settings.sys.platform', 'linux'):
                with self.assertRaises(RuntimeError):
                    Vault()
            mac.Keyring.assert_not_called()
            windows.WinVaultKeyring.assert_not_called()
            with patch('tongyu_desktop.settings.sys.platform', 'darwin'):
                mac.Keyring.return_value.set_password.side_effect = PermissionError('Keychain denied')
                with self.assertRaises(PermissionError):
                    Vault().write('test-scope', 'token', TOKEN)
            windows.WinVaultKeyring.assert_not_called()


if __name__=='__main__': unittest.main()
