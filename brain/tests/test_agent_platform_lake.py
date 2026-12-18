import json
from pathlib import Path
import tempfile
import unittest

import httpx

from diagnostics.agent_platform_lake import AgentPlatformClient, capture, checkpoint, saved_request, upload


AGENT = 'f5b7de28-e072-4680-ab9b-fe4c671de2e3'
ORIGIN = 'http://catalog.test'
PATH = '/api/v1/agents/' + AGENT + '/invoke'


class AgentPlatformLakeTests(unittest.TestCase):
    def client(self, mutate=None, result_mutate=None):
        requests = []
        def handler(request):
            requests.append(request)
            if request.method == 'GET':
                agent = {'id': AGENT, 'name': 'fixture', 'require_auth': False,
                         'call_url': ORIGIN + PATH, 'method': 'POST',
                         'request_example': {}, 'result_path': 'data.text'}
                if mutate:
                    mutate(agent)
                return httpx.Response(200, json={'items': [agent]})
            body = json.loads(request.content)
            result = {'code': 200, 'success': True, 'session_id': body['session_id'],
                      'data': {'text': 'connected', 'result': {}}}
            if result_mutate:
                result_mutate(result)
            return httpx.Response(200, json=result)
        http = httpx.Client(transport=httpx.MockTransport(handler))
        self.addCleanup(http.close)
        return AgentPlatformClient('http://forward.test', 'fixture-directory-secret', ORIGIN, http), requests

    def test_directory_key_is_not_forwarded_to_invoke(self):
        client, requests = self.client()
        record = client.invoke('fixture-account', AGENT, 'test', 'fixture-session')
        self.assertEqual(requests[0].headers['X-Catalog-Key'], 'fixture-directory-secret')
        self.assertNotIn('X-Catalog-Key', requests[1].headers)
        self.assertEqual(str(requests[1].url), 'http://forward.test' + PATH)
        self.assertEqual(record['response']['session_id'], record['session_id'])
        self.assertEqual(record['event_granularity'], 'agent_invocation')
        self.assertIsNone(record['model_usage'])
        self.assertFalse(record['training_eligible'])
        self.assertNotIn('fixture-directory-secret', json.dumps(record))

    def test_unapproved_origins_and_unpublished_or_authenticated_agents_are_not_invoked(self):
        changes = ({'call_url': 'http://other.test' + PATH}, {'call_url': None},
                   {'require_auth': True}, {'method': 'GET'}, {'request_example': None})
        for change in changes:
            with self.subTest(change=change):
                client, requests = self.client(lambda a: a.update(change))
                with self.assertRaises(ValueError):
                    client.invoke('fixture-account', AGENT, 'test')
                self.assertEqual([r.method for r in requests], ['GET'])

    def test_failed_or_uncorrelated_responses_are_not_reported_as_success(self):
        for change in ({'success': False}, {'session_id': 'wrong-session'}, {'data': {'text': ''}}):
            with self.subTest(change=change):
                client, _ = self.client(result_mutate=lambda r: r.update(change))
                with self.assertRaises(ValueError):
                    client.invoke('fixture-account', AGENT, 'test')

    def test_unknown_invocation_outcome_is_not_automatically_invoked_again(self):
        calls = []
        class Unavailable:
            def invoke(self, account, agent, message, session):
                calls.append(session)
                raise OSError('Connection lost after request')
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp) / 'checkpoint'
            with self.assertRaises(OSError):
                capture(directory, Unavailable(), 'fixture-account', AGENT, 'test', 'tongyu_fixture')
            with self.assertRaises(FileExistsError):
                capture(directory, Unavailable(), 'fixture-account', AGENT, 'test', 'tongyu_fixture')
            attempt = json.loads((directory / 'attempt.json').read_text())
            self.assertEqual(calls, [attempt['session_id']])

    def test_saved_upload_retries_keep_event_id_and_full_content(self):
        client, calls = self.client()
        record = client.invoke('fixture-account', AGENT, 'test', 'fixture-session')
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp) / 'checkpoint'
            request = checkpoint(directory, record, 'tongyu_fixture')
            event = request['events'][0]
            class Lake:
                corrupt = None
                def __init__(self):
                    self.payloads = []
                def request(self, method, path, **kwargs):
                    self.payloads.append(kwargs['json'])
                    return {'inserted': int(len(self.payloads) == 1), 'invalid': 0}
                def query(self, sql):
                    row = dict(event)
                    if self.corrupt:
                        row[self.corrupt] = 'different'
                    return [row]
            lake = Lake()
            self.assertTrue(upload(lake, directory, 0)['all_fields_match'])
            self.assertTrue(upload(lake, directory, 0)['all_fields_match'])
            self.assertEqual(lake.payloads, [request, request])
            self.assertEqual([r.method for r in calls], ['GET', 'POST'])
            for column in ('record_payload', 'account_id', 'session_id', 'payload_sha256'):
                lake.corrupt = column
                self.assertFalse(upload(lake, directory, 0)['all_fields_match'])
            self.assertEqual(saved_request(directory), request)
            changed = json.loads((directory / 'invocation.json').read_text())
            changed['response']['data']['text'] = 'tampered'
            (directory / 'invocation.json').write_text(json.dumps(changed))
            with self.assertRaises(ValueError):
                saved_request(directory)


if __name__ == '__main__':
    unittest.main()
