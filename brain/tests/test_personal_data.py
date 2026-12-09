import csv
import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from fastapi.testclient import TestClient

from tongyu_brain.gateway import create_gateway
from tongyu_brain.main import create_app
from tongyu_brain.platform import record_event, record_input, record_output, init_user_data
from tongyu_brain.redaction import redact
from test_brain import FakeQwen


class PersonalDataTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.app = create_gateway(create_app, Path(self.temp.name), FakeQwen())
        self.client = self.enterContext(TestClient(self.app))
        self.users = []
        for username in ('alice', 'bob'):
            payload = {'username': username, 'password': 'test-only-password-' + username}
            self.client.post('/api/auth/register', json=payload).raise_for_status()
            identity = self.client.post('/api/auth/login', json=payload).json()
            self.users.append(identity)
        self.a, self.b = ({'Authorization': 'Bearer ' + u['access_token']} for u in self.users)
        self.sid = self.client.post('/api/sessions', headers=self.a).json()['session_id']
        self.db = self.app.state.runtime.apps[self.users[0]['account_id']][0].state.db

    def export(self, **params):
        result = self.client.get('/api/workbench/export', headers=self.a, params=params)
        result.raise_for_status()
        return [json.loads(line) for line in result.text.splitlines()]

    def test_formats_filters_and_redaction(self):
        result = self.client.post('/api/chat', headers=self.a, json={
            'session_id': self.sid, 'message': 'password=secretABC Authorization: Bearer credential123'}).json()
        self.db.record('tool.result', 'failed', request_id=result['request_id'], session_id=self.sid,
                       details={'nested': {'api_key': 'secretDEF', 'password_hash': 'secretGHI'},
                                'usage': {'total_tokens': 15}})
        records = self.export(session_id=self.sid)
        text = json.dumps(records)
        for secret in ('secretABC', 'credential123', 'secretDEF', 'secretGHI', self.users[0]['access_token']):
            self.assertNotIn(secret, text)
        self.assertIn('total_tokens', text)
        self.assertTrue(all(r['schema_version'] == 2 and r['account_id'] == self.users[0]['account_id'] for r in records))
        self.assertEqual(self.client.get('/api/workbench/export', headers=self.a, params={'format': 'json', 'session_id': self.sid}).json(), records)
        csv_result = self.client.get('/api/workbench/export', headers=self.a, params={'format': 'csv', 'session_id': self.sid})
        self.assertEqual(len(list(csv.DictReader(io.StringIO(csv_result.text)))), len(records))
        self.assertEqual(self.export(since='2099-01-01T00:00:00Z'), [])
        for params in ({'since': '2026-01-01'}, {'since': '2026-01-02T00:00:00Z', 'until': '2026-01-01T00:00:00Z'}, {'format': 'xml'}):
            self.assertEqual(self.client.get('/api/workbench/export', headers=self.a, params=params).status_code, 422)
        self.assertEqual(self.client.get('/api/workbench/export', headers=self.b, params={'session_id': self.sid}).status_code, 404)
        self.assertNotIn(self.sid, self.client.get('/api/workbench/export', headers=self.b).text)

    def test_event_links_versions_and_deletion(self):
        tid = self.db.create_task('event fixture')
        self.db.save_plan(tid, {'steps': [{'id': 'p', 'agent_id': 'planner', 'instruction': 'plan', 'depends_on': []}]})
        self.db.record('agent.roster', 'ok', task_id=tid, details={'agents': [{'id': 'planner', 'catalog_version': 7}]})
        self.db.step_state(tid, 'p', 'planner', 'failed')
        record_event(self.db, 'tool.result', 'failed', source='tools.test', task_id=tid,
                     request_id='e' * 32, session_id=self.sid, agent_id='planner', step_id='p',
                     employee_version=7, details={'decision_summary': 'tool failed', 'token': 'DO-NOT-STORE'})
        rows = self.export(task_id=tid)
        self.assertTrue(all(r['task_id'] == tid for r in rows))
        event = next(r for r in rows if r['record_type'] == 'event')
        self.assertEqual((event['step_id'], event['employee_version'], event['source']), ('p', 7, 'tools.test'))
        step = next(r for r in rows if r['record_type'] == 'employee_step')
        self.assertEqual(step['employee_version'], 7)
        with self.db.connect() as c:
            self.assertNotIn('DO-NOT-STORE', c.execute('SELECT details FROM platform_events').fetchone()[0])
        with self.assertRaises(ValueError):
            record_event(self.db, 'tool.result', 'ok', source='tools.test', task_id='f' * 32)
        with self.assertRaises(ValueError):
            record_event(self.db, 'model.result', 'ok', source='model.test', details={'provider_reasoning': 'unapproved'})
        self.client.delete('/api/sessions/' + self.sid, headers=self.a).raise_for_status()
        self.assertFalse(any(r['record_type'] == 'event' for r in self.export()))

    def test_failure_recovery_and_truncation(self):
        record_input(self.db, 'e' * 32, self.sid, 'interrupted text')
        record_input(self.db, 'f' * 32, self.sid, 'failed text')
        self.db.record('chat.failed', 'failed', request_id='f' * 32, session_id=self.sid)
        init_user_data(self.db)
        init_user_data(self.db)
        reasons = {r['data']['request_id']: r['data']['finish_reason'] for r in self.export() if r['record_type'] == 'interaction_output'}
        self.assertEqual(reasons, {'e' * 32: 'interrupted', 'f' * 32: 'failed'})
        record_output(self.db, 'a' * 32, self.sid, 'partial', 'cancelled')
        self.client.post('/api/chat', headers=self.a, json={'session_id': self.sid, 'message': 'TRUNCATE'}).raise_for_status()
        outputs = [r for r in self.export() if r['record_type'] == 'interaction_output']
        self.assertEqual(next(r for r in outputs if r['data']['finish_reason'] == 'length')['status'], 'incomplete')
        self.assertEqual(next(r for r in outputs if r['data']['finish_reason'] == 'cancelled')['data']['answer'], 'partial')

    def test_upload_sources_and_account_isolation(self):
        body = ('before ' * 300 + '中文证据 NEEDLE after').encode()
        uploaded = self.client.post('/api/workbench/library/upload', headers=self.a, params={'filename': '../notes.txt'}, content=body)
        self.assertEqual(uploaded.status_code, 201, uploaded.text)
        nid = uploaded.json()['id']
        result = self.client.get('/api/workbench/tools/library-search', headers=self.a, params={'q': 'NEEDLE'}).json()['items']
        self.assertTrue(result)
        self.assertIn('NEEDLE', result[0]['preview'])
        self.assertIn('citation', result[0])
        url = result[0]['source_url']
        self.assertEqual(self.client.get(url, headers=self.a).status_code, 200)
        self.assertEqual(self.client.get(url, headers=self.b).status_code, 404)
        self.assertEqual(self.client.get('/api/workbench/tools/library-search', headers=self.b, params={'q': 'NEEDLE'}).json()['items'], [])
        self.client.delete('/api/workbench/library/' + nid, headers=self.a).raise_for_status()
        self.assertEqual(self.client.get(url, headers=self.a).status_code, 404)
        self.assertNotIn('NEEDLE', self.client.get('/api/workbench/export', headers=self.a).text)
        self.assertEqual(self.client.post('/api/workbench/library/upload', headers=self.a, params={'filename': 'bad.exe'}, content=b'bad').status_code, 415)

    def test_docx_and_malformed_documents(self):
        content = io.BytesIO()
        with zipfile.ZipFile(content, 'w') as z:
            z.writestr('word/document.xml', '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>DOCX evidence</w:t></w:r></w:p></w:body></w:document>')
        result = self.client.post('/api/workbench/library/upload', headers=self.a, params={'filename': 'test.docx'}, content=content.getvalue())
        self.assertEqual(result.status_code, 201, result.text)
        for filename in ('bad.docx', 'bad.pdf', 'bad.txt'):
            r = self.client.post('/api/workbench/library/upload', headers=self.a, params={'filename': filename}, content=b'\xffbad')
            self.assertIn(r.status_code, (422, 503))

    def test_pdf_text_upload_and_source_page(self):
        try:
            from pypdf import PdfWriter
            from pypdf.generic import DictionaryObject, NameObject, DecodedStreamObject
        except ImportError:
            self.skipTest('Optional PDF support not installed')
        pdf = PdfWriter()
        page = pdf.add_blank_page(width=612,height=792)
        font = DictionaryObject({NameObject('/Type'):NameObject('/Font'),
                                 NameObject('/Subtype'):NameObject('/Type1'),
                                 NameObject('/BaseFont'):NameObject('/Helvetica')})
        page[NameObject('/Resources')] = DictionaryObject({NameObject('/Font'):DictionaryObject({NameObject('/F1'):font})})
        stream = DecodedStreamObject()
        stream.set_data(b'BT /F1 12 Tf 72 720 Td (PDF evidence) Tj ET')
        page[NameObject('/Contents')] = stream
        data = io.BytesIO(); pdf.write(data)
        response = self.client.post('/api/workbench/library/upload',headers=self.a,params={'filename':'evidence.pdf'},content=data.getvalue())
        self.assertEqual(response.status_code,201,response.text)
        results = self.client.get('/api/workbench/tools/library-search',headers=self.a,params={'q':'evidence'}).json()['items']
        self.assertIn('PDF evidence',results[0]['preview'])
        self.assertEqual(results[0]['locator'],'page:1:char:0')

    def test_preferences_memories_feedback_consent(self):
        self.assertFalse(self.client.get('/api/workbench/consent', headers=self.a).json()['training'])
        mid = self.client.post('/api/workbench/memories', headers=self.a, json={'content': 'MEMORY_PRIVATE'}).json()['id']
        self.assertEqual(self.client.put('/api/workbench/memories/' + mid, headers=self.b, json={'content': 'attack'}).status_code, 404)
        self.client.put('/api/workbench/preferences/language', headers=self.a, json={'content': 'Chinese'}).raise_for_status()
        self.assertEqual(self.client.get('/api/workbench/preferences', headers=self.b).json()['items'], [])
        rid = self.client.post('/api/chat', headers=self.a, json={'session_id': self.sid, 'message': 'hi'}).json()['request_id']
        body = {'request_id': rid, 'rating': 1, 'comment': 'good'}
        self.assertEqual(self.client.put('/api/workbench/feedback', headers=self.b, json=body).status_code, 404)
        fid = self.client.put('/api/workbench/feedback', headers=self.a, json=body).json()['id']
        self.client.delete('/api/workbench/feedback/' + fid, headers=self.a).raise_for_status()
        self.client.delete('/api/workbench/memories/' + mid, headers=self.a).raise_for_status()
        self.assertNotIn('MEMORY_PRIVATE', self.client.get('/api/workbench/export', headers=self.a).text)
        for value in (True, False):
            self.assertEqual(self.client.put('/api/workbench/consent', headers=self.a, json={'training': value}).json()['training'], value)
        self.assertEqual(self.client.put('/api/workbench/consent', headers=self.a, json={'training': 'yes'}).status_code, 422)

    def test_gateway_protection_and_no_username_admin(self):
        self.assertEqual(self.client.get('/api/auth/me').status_code, 401)
        self.assertEqual(self.client.post('/api/auth/register', json={'username': 'admin', 'password': 'a-good-test-password', 'admin': True}).status_code, 422)
        self.assertEqual(self.client.post('/api/admin/publish', headers=self.a, json={}).status_code, 403)
        self.assertEqual(self.client.post('/api/chat', headers=self.a, content=b'x' * (256 * 1024 + 1)).status_code, 413)
        self.assertEqual(self.app.state.runtime.http_active, {})
        rt = self.app.state.runtime
        rt.http_active[self.users[0]['account_id']] = rt.account_http_limit
        try:
            self.assertEqual(self.client.get('/api/sessions', headers=self.a).status_code, 429)
            self.assertEqual(self.client.get('/api/sessions', headers=self.b).status_code, 200)
        finally:
            rt.http_active.clear()


class RedactionTests(unittest.TestCase):
    def test_nested_credentials_and_free_text(self):
        value = {'password': 'secret1', 'x-api-key': 'secret2', 'authorization': 'secret3',
                 'nested': [{'private_key': 'secret4', 'access_token': 'secret5'}],
                 'url': 'https://user:secret6@example.test/path?token=secret7',
                 'text': 'Bearer secret8 and api_key="secret9"', 'total_tokens': 42}
        text = json.dumps(redact(value))
        for n in range(1,10):
            self.assertNotIn('secret' + str(n), text)
        self.assertEqual(redact(value)['total_tokens'], 42)
