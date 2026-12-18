import copy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
import httpx

from diagnostics.fancyclaw_accounts import read_account_records
from tongyu_brain.accounts import AccountRegistry
from tongyu_brain.agent_platform_sync import CallStore, ExternalAgentEngine
from tongyu_brain.db import Database
from tongyu_brain.fancyclaw_export import convert, dumps
from tongyu_brain.fancyclaw_sync import (CONFIG_NAME, SCHEMAS, LivePublisher, MutationPending, TrinoLiveSink,
    atomic_json, build_snapshot, partition_merge_sql, private_read, read_table, stage_chunks, staging_events, targets_for)
from tongyu_brain.gateway import create_gateway
from tongyu_brain.lake_sso import LakeSso
from tongyu_brain.main import create_app
from tongyu_brain.platform import init_user_data
import test_fancyclaw_export as fixtures
from tests.test_brain import FakeQwen


class SsoTests(unittest.TestCase):
    def test_expired_sessions_are_renewed_with_csrf_and_without_persistent_cookies(self):
        state = {'authorised': False, 'posts': 0}

        def handler(r):
            if r.url.path == '/oauth2/auth':
                return httpx.Response(202 if state['authorised'] else 401)
            if r.url.path == '/oauth2/start':
                return httpx.Response(302, headers={'Location': 'http://identity.test/realms/realm/login'})
            if r.url.path.endswith('/login'):
                return httpx.Response(200, text='<form id="kc-form-login" action="/realms/realm/login-actions/authenticate">'
                    '<input name="csrf" type="hidden" value="fixture-csrf"></form>')
            if r.method == 'POST':
                self.assertEqual(r.url.host, 'identity.test')
                self.assertIn(b'csrf=fixture-csrf', r.content)
                self.assertIn(b'password=fixture-password', r.content)
                state['posts'] += 1
                state['authorised'] = True
                return httpx.Response(302, headers={'Location': 'http://lake.test/oauth2/callback'})
            return httpx.Response(200)

        client = httpx.Client(transport=httpx.MockTransport(handler))
        self.addCleanup(client.close)
        sso = LakeSso('http://identity.test', ['http://lake.test'], 'alice', 'fixture-password', client)
        sso.ensure('http://lake.test')
        sso.ensure('http://lake.test')
        self.assertEqual(state['posts'], 1)
        state['authorised'] = False
        sso.ensure('http://lake.test')
        self.assertEqual(state['posts'], 2)

    def test_unapproved_redirect_or_login_form_never_receives_credentials(self):
        for evil in ('http://evil.test/steal', 'http://lake.test/steal'):
            calls = []

            def handler(r):
                calls.append(r)
                if r.url.path == '/oauth2/auth':
                    return httpx.Response(401)
                if r.url.path == '/oauth2/start':
                    return httpx.Response(302, headers={'Location': 'http://identity.test/realms/r/login'})
                return httpx.Response(200, text='<form id="kc-form-login" action="' + evil + '"></form>')

            client = httpx.Client(transport=httpx.MockTransport(handler))
            with self.subTest(evil=evil), self.assertRaises(RuntimeError):
                LakeSso('http://identity.test', ['http://lake.test'], 'alice', 'fixture-password', client).ensure('http://lake.test')
            self.assertFalse(any(c.method == 'POST' for c in calls))
            client.close()


class ConversionTests(unittest.TestCase):
    account = 'a' * 32

    def fixture(self):
        return [{**r, 'account_id': self.account} for r in fixtures.FancyClawExportTests().fixture()]

    def test_unchanged_rows_keep_frozen_lineage_and_only_changed_days_are_published(self):
        first = build_snapshot(self.account, self.fixture())
        records = self.fixture() + [fixtures.trace(99, 'model.failed', '2026-12-12T00:00:00Z', status='failed',
                                                  details={'error_type': 'fixture'})]
        records[-1]['account_id'] = self.account
        second = build_snapshot(self.account, records, first)
        self.assertEqual(second['rows']['gold.ds_train_samples_v1'], first['rows']['gold.ds_train_samples_v1'])
        self.assertEqual(second['rows']['gold.ds_test_samples_v1'], first['rows']['gold.ds_test_samples_v1'])
        self.assertEqual(second['changed_days']['gold.ds_train_samples_v1'], [])
        self.assertEqual(second['changed_days']['ops.ds_run_facts_v1'], ['2026-12-12'])
        self.assertEqual(second['changed_days']['ops.ds_run_metrics_v1'], ['2026-12-12'])
        self.assertEqual(len(staging_events(second)), 2)

    def test_late_feedback_rewrites_earlier_sample_without_reassigning_session(self):
        records = self.fixture()
        first = build_snapshot(self.account, records)
        records.append(fixtures.record('feedback', {'id': 'feedback', 'request_id': 'request-1', 'session_id': 's',
            'rating': -1, 'created_at': '2026-12-15T00:00:00Z'}, account=self.account))
        second = build_snapshot(self.account, records, first)
        samples = list(second['rows']['gold.ds_train_samples_v1'].values()) + list(second['rows']['gold.ds_test_samples_v1'].values())
        self.assertTrue(all(s['implicit_negative_flag'] == 'true' for s in samples))
        self.assertEqual(len({s['split'] for s in samples}), 1)
        self.assertEqual(second['changed_days']['ops.ds_feedback_cases_v1'], ['2026-12-15'])
        self.assertIn('2026-12-11', second['changed_days']['gold.ds_train_samples_v1'] + second['changed_days']['gold.ds_test_samples_v1'])

    def test_reverted_source_has_new_staging_batch_and_unchanged_retry_keeps_it(self):
        records = self.fixture()
        first = build_snapshot(self.account, records)
        added = fixtures.trace(99, 'model.failed', '2026-12-12T00:00:00Z',
                               status='failed', details={'error_type': 'fixture'})
        second = build_snapshot(self.account, records + [{**added, 'account_id': self.account}], first)
        reverted = build_snapshot(self.account, records, second)
        self.assertEqual(reverted['source_hash'], first['source_hash'])
        self.assertNotEqual(reverted['batch_id'], first['batch_id'])
        self.assertEqual(reverted['changed_days']['ops.ds_run_facts_v1'], ['2026-12-12'])
        # Reversion only clears the added date; stale initial rows must not be
        # mistaken for this empty staging delta before the partition merge.
        self.assertEqual(staging_events(reverted), [])
        self.assertTrue(staging_events(first))
        unchanged = build_snapshot(self.account, records, reverted)
        self.assertEqual(unchanged['batch_id'], reverted['batch_id'])
        self.assertFalse(any(unchanged['changed_days'].values()))

    def test_removed_source_row_is_removed_without_full_table_delete(self):
        first = build_snapshot(self.account, self.fixture())
        records = [r for r in self.fixture() if not (r['record_type'] == 'interaction_turn' and r['data']['request_id'] == 'request-2')]
        second = build_snapshot(self.account, records, first)
        table = next(t for t in SCHEMAS if t.startswith('gold.') and second['changed_days'][t])
        sql = partition_merge_sql(second['targets'][table], table, SCHEMAS[table], second)
        self.assertTrue(sql.startswith('MERGE INTO'))
        self.assertIn('IS NOT DISTINCT FROM s.__replace_day', sql)
        self.assertNotIn('TRUNCATE', sql)
        self.assertNotIn('OVERWRITE', sql)
        self.assertIn('2026-12-11', sql)

    def test_external_invocation_is_operational_only_and_unknown_usage_is_null(self):
        record = {'schema_version': 1, 'account_id': self.account, 'record_type': 'agent_invocation',
                  'data': {'request_id': 'r', 'created_at': '2026-12-17T01:00:00Z', 'invocation': {
                      'account_id': self.account, 'finished_at': '2026-12-17T01:00:01.123456Z', 'agent_id': 'a',
                      'session_id': 's', 'trace_id': 'external-trace', 'success': True, 'latency_ms': 1000,
                      'training_eligible': False, 'request': {'input': {'message': 'private fixture'}},
                      'response': {'data': {'text': 'response'}}}}}
        b = build_snapshot(self.account, [record])
        self.assertFalse(b['rows']['gold.ds_train_samples_v1'])
        self.assertFalse(b['rows']['gold.ds_test_samples_v1'])
        facts = list(b['rows']['ops.ds_run_facts_v1'].values())
        self.assertEqual(len(facts), 1)
        self.assertEqual(facts[0]['channel'], 'tongyu.agent_platform')
        self.assertIsNone(facts[0]['in_tokens'])
        self.assertIsNone(facts[0]['cost_usd'])
        self.assertEqual(facts[0]['time_bucket'], '2026-12-17T01:00:01.123456Z')
        self.assertIsNone(next(iter(b['rows']['ops.ds_run_metrics_v1'].values()))['total_tokens'])
        record['data']['invocation']['account_id'] = 'b' * 32
        with self.assertRaises(ValueError):
            build_snapshot(self.account, [record])

    def test_source_identity_preserves_two_facts_with_identical_values_and_byte_limits(self):
        rows = [fixtures.trace(i, 'model.call', details={'finish_reason': 'stop'}) for i in (1, 2)]
        rows = [{**r, 'account_id': self.account} for r in rows]
        b = build_snapshot(self.account, rows)
        self.assertEqual(len(b['rows']['ops.ds_run_facts_v1']), 2)
        events = staging_events(b)
        chunks = stage_chunks(events, max_bytes=8192)
        self.assertEqual(sum(map(len, chunks)), len(events))
        self.assertEqual(len({e['event_id'] for e in events}), len(events))
        with self.assertRaises(ValueError):
            stage_chunks([{**events[0], 'record_payload': '中' * 10000}], max_bytes=8192)


class JournalTests(unittest.TestCase):
    def test_full_comparison_pages_beyond_5000_rows_pin_the_same_iceberg_snapshot(self):
        class Pages:
            calls = []
            def query(self, sql):
                self.calls.append(sql)
                if '$snapshots' in sql:
                    return [{'snapshot_id': 1234}]
                if 'COUNT(*)' in sql:
                    return [{'n': 6001}]
                import re
                offset = int(re.search(r'OFFSET (\d+)', sql)[1])
                return [{'value': str(i)} for i in range(offset, min(offset + 1000, 6001))]
        client = Pages()
        rows = read_table(client, 'gold.tongyu_fixture', [{'name': 'value', 'type': 'varchar'}])
        self.assertEqual(len(rows), 6001)
        self.assertEqual(rows[-1], {'value': '6000'})
        self.assertTrue(all('FOR VERSION AS OF 1234' in sql for sql in client.calls[1:]))

    def test_lost_commit_response_recovers_without_repeating_write(self):
        class Trino:
            client = httpx.Client()
            writes = 0
            running = False
            def execute(self, sql, on_submit):
                self.writes += 1
                on_submit('query-1')
                raise httpx.ReadTimeout('committed but response lost')
            def query(self, sql):
                return [{'query_id': 'query-1', 'state': 'RUNNING' if self.running else 'FINISHED'}]
        t = Trino()
        self.addCleanup(t.client.close)
        sink = TrinoLiveSink(t, None, 'http://lake.test')
        batch = {'operations': {}}
        with self.assertRaises(httpx.ReadTimeout):
            sink.mutate('MERGE fixture', batch, lambda: None)
        batch = json.loads(json.dumps(batch))  # Restart from the durable checkpoint.
        t.running = True
        with self.assertRaises(MutationPending):
            sink.mutate('MERGE fixture', batch, lambda: None)
        t.running = False
        sink.mutate('MERGE fixture', batch, lambda: None)
        self.assertEqual(t.writes, 1)
        self.assertEqual(next(iter(batch['operations'].values()))['state'], 'completed')
        self.assertNotIn('X-Trino-Source', t.client.headers)


class FakeSso:
    def __init__(self):
        self.client = httpx.Client()
    def ensure(self, app):
        pass
    def close(self):
        self.client.close()


class FakeSink:
    def __init__(self):
        self.batches = []
        self.fail = False
    def publish(self, batch, save):
        self.batches.append(copy.deepcopy(batch))
        save()
        if self.fail:
            self.fail = False
            raise httpx.ReadTimeout('fixture interruption')
        return {target: {'rows': len(batch['rows'][table]), 'all_fields_match': True}
                for table, target in batch['targets'].items()}
    def verify(self, batch):
        return self.publish(batch, lambda: None)


class WorkerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.registry = AccountRegistry(Path(self.tmp.name) / 'accounts')
        self.registry.init()
        self.cfg = {'accounts_root': str(self.registry.root), 'identity_origin': 'http://identity.test',
                    'lake_origin': 'http://lake.test', 'trino_origin': 'http://trino.test', 'username': 'fixture',
                    'password': 'fixture-password', 'interval_seconds': 60, 'verify_interval_seconds': 600}
        self.sso, self.sink = FakeSso(), FakeSink()
        self.addCleanup(self.sso.close)
        self.worker = LivePublisher(self.cfg, lambda: self.sink, self.sso)

    def account(self, name):
        aid = self.registry.create(name, 'fixture-password-123')['account_id']
        db = Database(self.registry.db_path(aid), account_id=aid)
        db.init()
        init_user_data(db)
        return aid, db

    def add_turn(self, db, rid):
        sid = db.create_session('fixture')
        db.save_turn(sid, rid, 'fixture input', 'fixture answer', {})

    def test_discovers_future_accounts_and_unchanged_cycle_performs_no_publication(self):
        aid, db = self.account('alice')
        self.add_turn(db, 'alice-one')
        before = hashlib.sha256(db.path.read_bytes()).hexdigest()
        self.worker.run_once()
        self.assertEqual(before, hashlib.sha256(db.path.read_bytes()).hexdigest())
        self.assertEqual(len(self.sink.batches), 1)
        self.worker.run_once()
        self.assertEqual(len(self.sink.batches), 1)
        other, db2 = self.account('bob')
        self.add_turn(db2, 'bob-one')
        self.worker.run_once()
        self.assertEqual(len(self.sink.batches), 2)
        self.assertNotEqual(targets_for(aid), targets_for(other))
        for account in (aid, other):
            status = private_read(self.worker.root / account / 'status.json')
            self.assertEqual(status['state'], 'verified')
            self.assertEqual(status['account_id'], account)

    def test_failed_frozen_batch_resumes_before_newer_source_is_published(self):
        aid, db = self.account('alice')
        self.add_turn(db, 'one')
        self.sink.fail = True
        self.worker.run_once()
        pending = self.worker.root / aid / 'pending.json'
        frozen = private_read(pending)['batch_id']
        self.assertFalse((pending.parent / 'committed.json').exists())
        self.add_turn(db, 'two')
        restarted = LivePublisher(self.cfg, lambda: self.sink, self.sso)
        restarted.run_once()
        self.assertEqual(self.sink.batches[-1]['batch_id'], frozen)
        self.assertFalse(pending.exists())
        restarted.run_once()
        self.assertNotEqual(self.sink.batches[-1]['batch_id'], frozen)
        self.assertEqual(len(self.sink.batches), 3)

    def test_empty_account_has_all_seven_tables_and_corrupt_account_does_not_block_others(self):
        alice, db = self.account('alice')
        bob, _ = self.account('bob')
        db.path.write_bytes(b'not a sqlite database')
        self.worker.run_once()
        self.assertEqual(private_read(self.worker.root / alice / 'status.json')['state'], 'retrying')
        self.assertEqual(private_read(self.worker.root / bob / 'status.json')['state'], 'verified')
        self.assertEqual(set(self.sink.batches[0]['rows']), set(SCHEMAS))

    def test_reads_completed_external_records_without_updating_native_db(self):
        aid, db = self.account('alice')
        store = CallStore(db.path, aid)
        row = store.enqueue('c' * 32, 'f5b7de28-e072-4680-ab9b-fe4c671de2e3', 'fixture')
        inv = {'account_id': aid, 'trace_id': 'trace', 'agent_id': row['agent_id'],
               'finished_at': '2026-12-17T01:00:01Z', 'success': True, 'training_eligible': False}
        store.complete(row, inv, 'succeeded')
        records, _ = read_account_records(db.path, aid, include_external=True)
        self.assertEqual(sum(r['record_type'] == 'agent_invocation' for r in records), 1)
        self.worker.run_once()
        self.assertEqual(len(self.sink.batches[0]['rows']['ops.ds_run_facts_v1']), 1)

    def test_workspace_and_private_chat_content_is_excluded_from_live_publication(self):
        aid, db = self.account('alice')
        private = db.create_task('[PRIVATE_WORKSPACE] customer workbook')
        other = db.create_task('plain public task')
        db.record('harness.started', 'ok', task_id=private, details={'workspace': True})
        sid = db.create_session('private')
        db.save_turn(sid, 'private-request', 'private input', 'private answer', {})
        db.record('chat.started', 'ok', session_id=sid, request_id='private-request', details={'lake_plain': False})
        self.add_turn(db, 'public-request')
        records, _ = read_account_records(db.path, aid, include_external=True)
        payload = dumps(records)
        self.assertNotIn('customer workbook', payload)
        self.assertNotIn('private input', payload)
        self.assertNotIn('private answer', payload)
        self.assertIn(other, payload)
        self.assertIn('public-request', payload)

    def test_authenticated_status_is_scoped_to_the_callers_account(self):
        alice, _ = self.account('alice')
        bob, _ = self.account('bob')
        atomic_json(self.registry.root / CONFIG_NAME, self.cfg)
        atomic_json(self.worker.root / alice / 'status.json',
                    {'enabled': True, 'account_id': alice, 'state': 'verified', 'targets': targets_for(alice)})
        async def idle(engine):
            import asyncio
            await asyncio.Future()
        with patch.object(ExternalAgentEngine, 'run', idle), TestClient(create_gateway(create_app, self.registry.root, FakeQwen())) as c:
            def login(name):
                return {'Authorization': 'Bearer ' + c.post('/api/auth/login', json={
                    'username': name, 'password': 'fixture-password-123'}).json()['access_token']}
            self.assertEqual(c.get('/api/fancyclaw/status').status_code, 401)
            a = c.get('/api/fancyclaw/status', headers=login('alice')).json()
            b = c.get('/api/fancyclaw/status', headers=login('bob')).json()
            self.assertEqual(a['state'], 'verified')
            self.assertEqual(b['state'], 'waiting')
            self.assertEqual(b['account_id'], bob)
            self.assertNotIn(alice, dumps(b))


if __name__ == '__main__':
    unittest.main()
