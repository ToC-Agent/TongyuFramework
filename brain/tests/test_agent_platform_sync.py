import asyncio
import copy
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
import httpx

from tongyu_brain.accounts import AccountRegistry
from tongyu_brain.agent_platform_sync import (CONFIG_NAME, CallStore, ExternalAgentEngine,
                                               LakeTransport, account_coverage, load_config, now, policy_for)
from tongyu_brain.db import Database
from tongyu_brain.gateway import create_gateway
from tongyu_brain.main import create_app
from tests.test_brain import FakeQwen


AGENT = 'f5b7de28-e072-4680-ab9b-fe4c671de2e3'
RID = 'a' * 32
PASSWORD = 'fixture-password-12345'


def config(aid):
    return {'enabled': True, 'agent_origin': 'http://agent.example', 'catalog_key': 'fixture-catalog-secret',
            'lake_origin': 'http://lake.example', 'lake_agent_token': 'agt_fixture_secret',
            'lake_query_key': 'dlk_fixture_query_secret',
            'accounts': {aid: {'prefix': 'tongyu_fixture', 'agents': [AGENT]}}}


def save_config(root, aid):
    path = root / CONFIG_NAME
    path.write_text(json.dumps(config(aid)))
    path.chmod(0o600)


class FakeAgent:
    def __init__(self):
        self.calls = []
        self.error = None

    def invoke(self, aid, agent_id, message, session_id, purpose):
        self.calls.append((aid, agent_id, message, session_id))
        if self.error:
            raise self.error
        return {'schema_version': 'agent-platform-invocation-v1', 'account_id': aid, 'agent_id': agent_id,
                'session_id': session_id, 'trace_id': 'agent-platform:' + agent_id + ':' + session_id,
                'started_at': now(), 'finished_at': now(), 'success': True,
                'request': {'session_id': session_id, 'input': {'message': message, 'data': {}}},
                'response': {'code': 200, 'success': True, 'session_id': session_id, 'data': {'text': 'answer'}},
                'purpose': purpose, 'training_eligible': False, 'model_usage': None, 'cost': None}

    def close(self):
        pass


class FakeLake:
    def __init__(self):
        self.events = []
        self.targets = []
        self.lose_first_response = False
        self.mismatch = False

    def ingest(self, target, event):
        self.targets.append(target)
        self.events.append(copy.deepcopy(event))
        if self.lose_first_response and len(self.events) == 1:
            raise httpx.ReadTimeout('response lost after lake accepted the event')

    def readback(self, target, event):
        return 'mismatch' if self.mismatch else 'verified'

    def close(self):
        pass


class QueueTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / 'accounts'
        self.registry = AccountRegistry(self.root)
        self.registry.init()
        self.account = self.registry.create('alice', PASSWORD)['account_id']
        path = self.registry.db_path(self.account)
        Database(path, account_id=self.account).init()
        save_config(self.root, self.account)
        self.store = CallStore(path, self.account)
        self.agent, self.lake = FakeAgent(), FakeLake()

    def engine(self):
        return ExternalAgentEngine(self.registry, lambda cfg: self.agent, lambda cfg: self.lake)

    def test_concurrent_claim_and_duplicate_request_do_not_repeat_the_model(self):
        first = self.store.enqueue(RID, AGENT, 'message')
        self.assertEqual(first, self.store.enqueue(RID, AGENT, 'message'))
        with self.assertRaises(ValueError):
            self.store.enqueue(RID, AGENT, 'different')
        with ThreadPoolExecutor(max_workers=2) as executor:
            claims = list(executor.map(lambda _: self.store.claim(), range(2)))
        self.assertEqual(sum(row is not None for row in claims), 1)

    def test_delivery_retry_reuses_frozen_event_without_invoking_model_again(self):
        self.store.enqueue(RID, AGENT, 'message')
        self.lake.lose_first_response = True
        engine = self.engine()
        engine.run_once()
        self.assertEqual(self.store.get(RID)['invocation_state'], 'succeeded')
        self.assertEqual(self.store.get(RID)['delivery_state'], 'pending')
        with self.store.connect() as c:
            c.execute('UPDATE external_agent_calls SET next_attempt=0')
        engine.run_once()
        self.assertEqual(len(self.agent.calls), 1)
        self.assertEqual(self.lake.events[0], self.lake.events[1])
        self.assertEqual(self.store.get(RID)['delivery_state'], 'verified')
        self.assertIsNotNone(self.store.get(RID)['verified_at'])

    def test_service_restart_does_not_reinvoke_an_unknown_inflight_call(self):
        self.store.enqueue(RID, AGENT, 'message')
        self.store.claim()
        self.engine().run_once()
        row = self.store.get(RID)
        self.assertEqual(row['invocation_state'], 'unknown')
        self.assertEqual(row['delivery_state'], 'verified')
        self.assertIsNone(json.loads(row['record_payload'])['success'])
        self.assertEqual(self.agent.calls, [])

    def test_queued_calls_resume_and_verified_calls_remain_complete_after_restart(self):
        self.store.enqueue(RID, AGENT, 'message')
        self.engine().run_once()
        self.engine().run_once()
        self.assertEqual(len(self.agent.calls), 1)
        self.assertEqual(len(self.lake.events), 1)
        self.assertEqual(CallStore(self.store.path, self.account).get(RID)['delivery_state'], 'verified')

    def test_readback_mismatch_never_becomes_verified(self):
        self.lake.mismatch = True
        self.store.enqueue(RID, AGENT, 'message')
        self.engine().run_once()
        self.assertEqual(self.store.get(RID)['delivery_state'], 'blocked')
        self.assertIsNone(self.store.get(RID)['verified_at'])

    def test_provider_failure_is_archived_and_is_not_retried(self):
        self.agent.error = httpx.ReadTimeout('model request outcome unknown')
        self.store.enqueue(RID, AGENT, 'password=fixture-sensitive-text')
        engine = self.engine()
        engine.run_once()
        engine.run_once()
        self.assertEqual(len(self.agent.calls), 1)
        row = self.store.get(RID)
        self.assertEqual(row['invocation_state'], 'unknown')
        self.assertEqual(row['delivery_state'], 'verified')
        self.assertNotIn('fixture-sensitive-text', row['record_payload'])

    def test_external_sessions_and_records_are_isolated_by_account(self):
        other = self.registry.create('bob', PASSWORD)['account_id']
        path = self.registry.db_path(other)
        Database(path, account_id=other).init()
        own = self.store.enqueue(RID, AGENT, 'private message')
        other_store = CallStore(path, other)
        self.assertIsNone(other_store.get(RID))
        theirs = other_store.enqueue(RID, AGENT, 'other message')
        self.assertNotEqual(own['session_id'], theirs['session_id'])

    def test_configuration_requires_private_credentials_and_explicit_account(self):
        self.assertEqual(list(load_config(self.root)['accounts']), [self.account])
        path = self.root / CONFIG_NAME
        path.chmod(0o644)
        with self.assertRaises(ValueError):
            load_config(self.root)

    def enable_all(self):
        cfg = config(self.account)
        cfg['default_account_policy'] = {'prefix': 'tongyu_accounts', 'agents': [AGENT]}
        (self.root / CONFIG_NAME).write_text(json.dumps(cfg))
        return cfg

    def test_all_account_policy_preserves_override_and_discovers_new_accounts(self):
        cfg = self.enable_all()
        other = self.registry.create('bob', PASSWORD)['account_id']
        self.assertEqual(policy_for(cfg, self.account)['prefix'], 'tongyu_fixture')
        self.assertEqual(policy_for(cfg, other)['prefix'], 'tongyu_accounts')
        self.assertIsNone(policy_for(cfg, '../invalid'))
        self.assertTrue(all(row['enabled'] for row in account_coverage(self.registry)))
        path = self.registry.db_path(other)
        Database(path, account_id=other).init()
        self.store.enqueue(RID, AGENT, 'alice message')
        bob = CallStore(path, other)
        bob.enqueue(RID, AGENT, 'bob message')
        engine = self.engine()
        engine.run_once()
        self.assertEqual(self.store.get(RID)['delivery_state'], 'verified')
        self.assertEqual(bob.get(RID)['delivery_state'], 'verified')
        self.assertEqual(set(self.lake.targets), {'silver.tongyu_fixture_agent_calls_v1', 'silver.tongyu_accounts_agent_calls_v1'})
        self.assertEqual({e['account_id'] for e in self.lake.events}, {self.account, other})
        fresh = self.registry.create('carol', PASSWORD)['account_id']
        Database(self.registry.db_path(fresh), account_id=fresh).init()
        carol = CallStore(self.registry.db_path(fresh), fresh)
        carol.enqueue(RID, AGENT, 'carol message')
        engine.run_once()
        self.assertEqual(carol.get(RID)['delivery_state'], 'verified')
        self.assertEqual(len(self.agent.calls), 3)

    def test_one_broken_account_does_not_stop_other_accounts(self):
        self.enable_all()
        other = self.registry.create('bob', PASSWORD)['account_id']
        Database(self.registry.db_path(other), account_id=other).init()
        bob = CallStore(self.registry.db_path(other), other)
        bob.enqueue(RID, AGENT, 'bob message')
        self.store.path.write_bytes(b'not a database')
        self.engine().run_once()
        self.assertEqual(bob.get(RID)['delivery_state'], 'verified')
        self.assertEqual(len(self.agent.calls), 1)

    def test_multiple_explicit_accounts_and_invalid_default_configuration(self):
        cfg = config(self.account)
        cfg['accounts']['b' * 32] = {'prefix': 'tongyu_bob', 'agents': [AGENT]}
        path = self.root / CONFIG_NAME
        path.write_text(json.dumps(cfg))
        self.assertEqual(len(load_config(self.root)['accounts']), 2)
        cfg['default_account_policy'] = {'prefix': 'unsafe;sql', 'agents': [AGENT]}
        path.write_text(json.dumps(cfg))
        with self.assertRaises(ValueError):
            load_config(self.root)


class LakeTransportTests(unittest.TestCase):
    def test_ingest_and_query_credentials_are_separate_and_readback_checks_account(self):
        aid = 'b' * 32
        cfg = config(aid)
        event = {'event_id': 'c' * 64, 'account_id': aid, 'agent_id': AGENT, 'session_id': 'session',
                 'trace_id': 'trace', 'payload_sha256': 'd' * 64, 'record_payload': '{}'}
        calls = []

        def handler(request):
            calls.append(request)
            if request.url.path.endswith('/ingest/events'):
                return httpx.Response(200, json={'accepted': 1, 'inserted': 1, 'duplicates': 0, 'invalid': 0})
            row = {**event, 'account_id': 'other-account'}
            return httpx.Response(200, json={'columns': list(row), 'rows': [list(row.values())]})

        client = httpx.Client(transport=httpx.MockTransport(handler))
        self.addCleanup(client.close)
        lake = LakeTransport(cfg, client)
        lake.ingest('silver.tongyu_fixture_agent_calls_v1', event)
        self.assertEqual(lake.readback('silver.tongyu_fixture_agent_calls_v1', event), 'mismatch')
        self.assertEqual(calls[0].headers['X-Agent-Token'], cfg['lake_agent_token'])
        self.assertEqual(calls[0].headers['X-API-Key'], 'agent')
        self.assertNotIn('X-Agent-Token', calls[1].headers)
        self.assertEqual(calls[1].headers['X-API-Key'], cfg['lake_query_key'])


class RouteTests(unittest.TestCase):
    def test_all_existing_and_future_accounts_can_use_their_own_routes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / 'accounts'
            registry = AccountRegistry(root)
            registry.init()
            alice = registry.create('alice', PASSWORD)['account_id']
            registry.create('bob', PASSWORD)
            save_config(root, alice)
            cfg = config(alice)
            cfg['default_account_policy'] = {'prefix': 'tongyu_accounts', 'agents': [AGENT]}
            path = root / CONFIG_NAME
            path.write_text(json.dumps(cfg))
            saved = path.read_bytes()

            async def idle(engine):
                await asyncio.Future()

            with patch.object(ExternalAgentEngine, 'run', idle), patch('tongyu_brain.agent_platform_sync.AgentPlatformClient.agents', return_value=[{'id': AGENT, 'name': 'chat'}]):
                with TestClient(create_gateway(create_app, root, FakeQwen())) as client:
                    def login(name):
                        response = client.post('/api/auth/login', json={'username': name, 'password': PASSWORD})
                        self.assertEqual(response.status_code, 200)
                        return {'Authorization': 'Bearer ' + response.json()['access_token']}

                    own, other = login('alice'), login('bob')
                    body = {'request_id': RID, 'agent_id': AGENT, 'message': 'alice private message'}
                    a = client.post('/api/agent-platform/calls', headers=own, json=body).json()
                    self.assertEqual(client.get('/api/agent-platform/calls/' + RID, headers=other).status_code, 404)
                    b = client.post('/api/agent-platform/calls', headers=other, json={**body, 'message': 'bob private message'}).json()
                    self.assertNotEqual(a['session_id'], b['session_id'])
                    self.assertNotIn('alice private message', client.get('/api/agent-platform/calls', headers=other).text)
                    for headers in (own, other):
                        self.assertEqual(client.get('/api/agent-platform/agents', headers=headers).status_code, 200)
                        self.assertTrue(client.get('/api/agent-platform/status', headers=headers).json()['enabled'])
                        self.assertEqual(client.post('/api/agent-platform/calls', headers=headers, json={**body, 'account_id': 'other'}).status_code, 422)
                    self.assertEqual(client.post('/api/auth/register', json={'username': 'carol', 'password': PASSWORD}).status_code, 201)
                    future = login('carol')
                    self.assertTrue(client.get('/api/agent-platform/status', headers=future).json()['enabled'])
                    self.assertEqual(client.post('/api/agent-platform/calls', headers=future, json=body).status_code, 202)
                    self.assertEqual(path.read_bytes(), saved)

    def test_existing_account_authentication_and_account_policy_protect_all_routes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / 'accounts'
            registry = AccountRegistry(root)
            registry.init()
            aid = registry.create('alice', PASSWORD)['account_id']
            registry.create('bob', PASSWORD)
            save_config(root, aid)

            async def idle(engine):
                await asyncio.Future()

            with patch.object(ExternalAgentEngine, 'run', idle):
                with TestClient(create_gateway(create_app, root, FakeQwen())) as client:
                    def login(username):
                        token = client.post('/api/auth/login', json={'username': username, 'password': PASSWORD}).json()['access_token']
                        return {'Authorization': 'Bearer ' + token}

                    own, other = login('alice'), login('bob')
                    body = {'request_id': RID, 'agent_id': AGENT, 'message': 'private message'}
                    self.assertEqual(client.post('/api/agent-platform/calls', json=body).status_code, 401)
                    self.assertEqual(client.post('/api/agent-platform/calls', headers=other, json=body).status_code, 403)
                    self.assertEqual(client.post('/api/agent-platform/calls', headers=own, json={**body, 'account_id': 'other'}).status_code, 422)
                    first = client.post('/api/agent-platform/calls', headers=own, json=body)
                    self.assertEqual(first.status_code, 202)
                    self.assertEqual(client.post('/api/agent-platform/calls', headers=own, json=body).json()['session_id'], first.json()['session_id'])
                    self.assertEqual(client.post('/api/agent-platform/calls', headers=own, json={**body, 'message': 'different'}).status_code, 409)
                    self.assertEqual(client.get('/api/agent-platform/calls/' + RID, headers=own).status_code, 200)
                    self.assertEqual(client.get('/api/agent-platform/calls/' + RID, headers=other).status_code, 403)
                    self.assertNotIn('fixture-catalog-secret', client.get('/api/agent-platform/calls', headers=own).text)
                    self.assertEqual(client.get('/agent-platform').status_code, 200)


if __name__ == '__main__':
    unittest.main()
