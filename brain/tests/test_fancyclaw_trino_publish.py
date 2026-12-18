from contextlib import redirect_stdout
import copy
from datetime import datetime, timedelta
import io
import json
from pathlib import Path
import re
import tempfile
import unittest

import httpx

from diagnostics.fancyclaw_trino_publish import (TrinoClient, TrinoQueryError,
                                                check_staging, publish_trino, trino_plan)
from tongyu_brain.fancyclaw_export import SCHEMA_FILE, write_bundle
import test_fancyclaw_export as fixtures


class TrinoProtocolTests(unittest.TestCase):
    def client(self, handler):
        client = TrinoClient('https://trino.example', None, 'account-user',
                             client=httpx.Client(transport=httpx.MockTransport(handler)))
        self.addCleanup(client.client.close)
        return client

    def test_all_pages_are_read_before_reporting_success(self):
        calls = []

        def handler(request):
            calls.append(request)
            if len(calls) == 1:
                return httpx.Response(200, json={'id': 'q1', 'nextUri': 'https://trino.example/v1/statement/q1/1'})
            if len(calls) == 2:
                return httpx.Response(200, json={'id': 'q1', 'columns': [{'name': 'n'}], 'data': [[1]],
                                          'nextUri': 'https://trino.example/v1/statement/q1/2'})
            return httpx.Response(200, json={'id': 'q1', 'data': [[2]]})

        submitted = []
        result = self.client(handler).execute('SELECT n FROM t', on_submit=submitted.append)
        self.assertEqual(result['rows'], [{'n': 1}, {'n': 2}])
        self.assertEqual(submitted, ['q1'])
        self.assertEqual([r.method for r in calls], ['POST', 'GET', 'GET'])
        self.assertEqual(calls[0].headers['X-Trino-User'], 'account-user')

    def test_late_query_failure_and_unknown_http_outcome_are_not_success_or_retried(self):
        calls = []

        def late_error(request):
            calls.append(request)
            if len(calls) == 1:
                return httpx.Response(200, json={'id': 'q1', 'nextUri': 'https://trino.example/v1/statement/q1/1'})
            return httpx.Response(200, json={'id': 'q1', 'error': {'errorName': 'DENIED', 'message': 'Denied'}})

        with self.assertRaises(TrinoQueryError):
            self.client(late_error).execute('INSERT INTO t SELECT 1')
        self.assertEqual(sum(r.method == 'POST' for r in calls), 1)
        calls.clear()

        def lost_response(request):
            calls.append(request)
            raise httpx.ReadTimeout('response lost', request=request)

        with self.assertRaises(httpx.ReadTimeout):
            self.client(lost_response).execute('INSERT INTO t SELECT 1')
        self.assertEqual(len(calls), 1)

    def test_result_links_cannot_forward_authentication_outside_the_gateway(self):
        for url in ('https://other.example/v1/statement/q/1',
                    'http://trino.example/v1/statement/q/1', 'https://trino.example/admin'):
            with self.subTest(url=url):
                calls = []

                def handler(request):
                    calls.append(request)
                    return httpx.Response(200, json={'id': 'q', 'nextUri': url})

                with self.assertRaisesRegex(RuntimeError, 'outside'):
                    self.client(handler).execute('SELECT 1')
                self.assertEqual(len(calls), 1)


class MemoryTrino:
    user = 'account-user'

    def __init__(self, bundle, plan):
        self.plan = plan
        schemas = json.loads(SCHEMA_FILE.read_text())['tables']
        self.schemas = copy.deepcopy(schemas)
        self.dest_schemas = {dst: schemas[src] for src, dst in plan['targets'].items()}
        self.expected = {dst: [json.loads(line) for line in (bundle / (src + '.jsonl')).read_text().splitlines()]
                         for src, dst in plan['targets'].items()}
        self.staging = json.loads((bundle / 'staging-request.json').read_text())['events']
        self.tables = {}
        self.mutations = []
        self.unknown_outcome = False

    def query(self, sql):
        if sql == 'SELECT current_user AS actor':
            return [{'actor': self.user}]
        if 'FROM iceberg.information_schema.columns' in sql:
            namespace = re.search("table_schema='([^']+)'", sql)[1]
            name = re.search("table_name='([^']+)'", sql)[1]
            return copy.deepcopy(self.schemas.get(namespace + '.' + name, []))
        table = sql.split('FROM iceberg.')[1].split()[0]
        if table == self.plan['staging']:
            if 'COUNT(*)' in sql:
                return [{'n': len(self.staging), 'unique_events': len({r['event_id'] for r in self.staging})}]
            return copy.deepcopy(self.staging)
        if 'COUNT(*)' in sql:
            return [{'n': len(self.tables[table])}]
        return copy.deepcopy(self.tables[table])

    def execute(self, sql, on_submit=None):
        self.mutations.append(sql)
        qid = 'q' + str(len(self.mutations))
        on_submit(qid)
        if self.unknown_outcome:
            raise httpx.ReadTimeout('query response lost')
        if sql.startswith('CREATE TABLE'):
            target = re.search(r'CREATE TABLE IF NOT EXISTS iceberg\.([a-z0-9_.]+)', sql)[1]
            self.schemas[target] = copy.deepcopy(self.dest_schemas[target])
            self.tables[target] = []
        else:
            target = re.search(r'INSERT INTO iceberg\.([a-z0-9_.]+)', sql)[1]
            self.tables[target].extend(copy.deepcopy(self.expected[target]))
        return {'query_id': qid, 'update_count': None}


class TrinoPublicationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        source = root / 'source.jsonl'
        source.write_text(''.join(json.dumps(r) + '\n' for r in fixtures.FancyClawExportTests().fixture()))
        self.bundle = root / 'bundle'
        write_bundle(source, self.bundle)
        self.plan = trino_plan(self.bundle, 'tongyu_fixture')
        self.client = MemoryTrino(self.bundle, self.plan)

    def publish(self):
        with redirect_stdout(io.StringIO()):
            return publish_trino(self.client, self.bundle, self.plan)

    def test_large_staging_is_read_in_ordered_pages_and_late_corruption_is_rejected(self):
        template = self.client.staging[0]
        events = [{**template, 'event_id': f'{i:064x}'} for i in range(6001)]
        request = json.loads((self.bundle / 'staging-request.json').read_text())
        request['events'] = events
        (self.bundle / 'staging-request.json').write_text(json.dumps(request))
        self.plan['stage_rows'] = len(events)
        calls = []
        class Pages:
            corrupt = False
            def query(self, sql):
                calls.append(sql)
                previous = re.search("AND event_id>'([^']*)'", sql)[1]
                rows = copy.deepcopy([e for e in events if e['event_id'] > previous][:1000])
                if self.corrupt and rows and rows[-1]['event_id'] == events[-1]['event_id']:
                    rows[-1]['record_payload'] = '{}'
                return rows
        client = Pages()
        self.assertEqual(check_staging(client, self.bundle, self.plan)['rows'], 6001)
        self.assertEqual(len(calls), 7)
        client.corrupt = True
        with self.assertRaisesRegex(RuntimeError, 'Staging does not exactly match'):
            check_staging(client, self.bundle, self.plan)

    def test_seven_tables_are_verified_and_repeat_publication_performs_no_writes(self):
        first = self.publish()
        self.assertTrue(first['upload_completed'])
        self.assertEqual(len(first['tables']), 7)
        self.assertTrue(any(not rows for rows in self.client.tables.values()))
        writes = len(self.client.mutations)
        second = self.publish()
        self.assertTrue(second['upload_completed'])
        self.assertEqual(len(second['skipped_tables']), 7)
        self.assertEqual(len(self.client.mutations), writes)
        self.assertTrue(all('.tongyu_fixture_' in sql for sql in self.client.mutations))
        self.assertTrue(all('location' not in sql.lower() and 'OVERWRITE' not in sql
                            for sql in self.client.mutations))

    def test_changed_staging_payload_blocks_every_mutation(self):
        self.client.staging[0]['record_payload'] = '{}'
        with self.assertRaisesRegex(RuntimeError, 'Staging does not exactly match'):
            self.publish()
        self.assertEqual(self.client.mutations, [])

    def test_ingest_time_truncation_is_reported_without_weakening_payload_comparison(self):
        path = self.bundle / 'staging-request.json'
        request = json.loads(path.read_text())
        row = request['events'][0]
        row['event_time'] = datetime.fromisoformat(row['event_time']).replace(microsecond=123456).isoformat()
        path.write_text(json.dumps(request))
        self.client.staging = copy.deepcopy(request['events'])
        for row in self.client.staging:
            row['event_time'] = datetime.fromisoformat(row['event_time']).strftime('%Y-%m-%d %H:%M:%S')
        self.assertTrue(self.publish()['upload_completed'])
        preflight = json.loads((self.bundle / 'trino-preflight.json').read_text())['staging']
        self.assertTrue(preflight['all_payload_fields_match'])
        self.assertFalse(preflight['all_fields_match'])
        self.assertGreater(preflight['event_time_precision_loss_rows'], 0)

    def test_a_changed_event_second_still_blocks_every_mutation(self):
        row = self.client.staging[0]
        row['event_time'] = (datetime.fromisoformat(row['event_time']) + timedelta(seconds=1)).isoformat()
        with self.assertRaisesRegex(RuntimeError, 'event time differs'):
            self.publish()
        self.assertEqual(self.client.mutations, [])

    def test_live_schema_drift_blocks_every_mutation(self):
        self.client.schemas['gold.ds_train_samples_v1'][-1]['type'] = 'varchar'
        with self.assertRaisesRegex(RuntimeError, 'source schema differs'):
            self.publish()
        self.assertEqual(self.client.mutations, [])

    def test_existing_content_mismatch_is_not_replaced(self):
        target = next(t for t, rows in self.client.expected.items() if rows and 'messages' in rows[0])
        self.client.schemas[target] = copy.deepcopy(self.client.dest_schemas[target])
        self.client.tables[target] = copy.deepcopy(self.client.expected[target])
        self.client.tables[target][0]['messages'] = '[]'
        with self.assertRaisesRegex(RuntimeError, 'refuses to replace'):
            self.publish()
        self.assertEqual(self.client.mutations, [])

    def test_unknown_mutation_outcome_blocks_automatic_replay(self):
        self.client.unknown_outcome = True
        with self.assertRaises(httpx.ReadTimeout):
            self.publish()
        self.assertEqual(len(self.client.mutations), 1)
        journal = list((self.bundle / 'trino-publication').glob('*.json'))
        self.assertEqual(json.loads(journal[0].read_text())['state'], 'unknown')
        self.client.unknown_outcome = False
        with self.assertRaisesRegex(RuntimeError, 'Resolve the previous query outcome'):
            self.publish()
        self.assertEqual(len(self.client.mutations), 1)


if __name__ == '__main__':
    unittest.main()
