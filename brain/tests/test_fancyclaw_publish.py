from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import patch

from diagnostics.fancyclaw_publish import canonical_row, prepare, publish, stage_snapshot, staging_batches, verify
from tongyu_brain.fancyclaw_export import write_bundle
import test_fancyclaw_export as fixtures


class FancyClawPublishTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        source = root / 'source.jsonl'
        source.write_text(''.join(json.dumps(r) + '\n' for r in fixtures.FancyClawExportTests().fixture()))
        self.bundle = root / 'bundle'
        write_bundle(source, self.bundle)
        self.plan = prepare(self.bundle, 'tongyu_fixture')

    def test_staging_batches_preserve_unicode_content_and_stable_event_ids(self):
        payload = {'source': 'fixture', 'target': 'silver.fixture', 'auto_sink': True,
                   'events': [{'event_id': str(i), 'content': '中文' * 150} for i in range(12)]}
        chunks = staging_batches(payload, max_bytes=2048, max_events=2)
        self.assertGreater(len(chunks), 1)
        self.assertEqual([e for c in chunks for e in c['events']], payload['events'])
        for chunk in chunks:
            self.assertLessEqual(len(json.dumps(chunk, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()), 2048)
            self.assertLessEqual(len(chunk['events']), 2)
        payload['events'].append({'event_id': 'huge', 'content': '中' * 4000})
        with self.assertRaises(ValueError):
            staging_batches(payload, max_bytes=2048)

    def test_chunk_retry_reuses_event_ids_after_a_lost_acceptance_response(self):
        import httpx
        plan = self.plan
        class ChunkLake:
            def __init__(self):
                self.seen = set()
                self.calls = []
                self.lost = False
            def request(self, method, path, **kwargs):
                self.calls.append((path, kwargs['json']))
                events = kwargs['json']['events']
                inserted = sum(e['event_id'] not in self.seen for e in events)
                self.seen.update(e['event_id'] for e in events)
                if not self.lost:
                    self.lost = True
                    raise httpx.ReadTimeout('accepted but response lost')
                return {'accepted': len(events), 'inserted': inserted, 'duplicates': len(events)-inserted, 'invalid': 0}
            def query(self, sql):
                if 'information_schema.tables' in sql:
                    return [{'table_name': plan['staging'].split('.')[1]}]
                return [{'n': len(self.seen), 'unique_events': len(self.seen)}]
        lake = ChunkLake()
        with self.assertRaises(httpx.ReadTimeout):
            stage_snapshot(lake, self.bundle, plan, max_bytes=65536)
        with redirect_stdout(io.StringIO()):
            receipt = stage_snapshot(lake, self.bundle, plan, max_bytes=65536)
        self.assertTrue(receipt['persisted'])
        self.assertEqual(lake.calls[0], lake.calls[1])
        self.assertEqual(len(lake.seen), plan['stage_rows'])
        self.assertTrue(all(path == '/api/cli/ingest' for path, body in lake.calls))

    def test_staging_acceptance_waits_for_background_sink_without_global_flush(self):
        plan = self.plan
        class AsyncLake:
            def __init__(self):
                self.requests = []
                self.polls = 0
            def request(self, method, path, **kwargs):
                self.requests.append(path)
                n = len(kwargs['json']['events'])
                return {'inserted': n, 'accepted': n, 'invalid': 0}
            def query(self, sql):
                if 'information_schema.tables' in sql:
                    self.polls += 1
                    return [] if self.polls == 1 else [{'table_name': 'created_later'}]
                self.polls += 1
                n = 1 if self.polls == 3 else plan['stage_rows']
                return [{'n': n, 'unique_events': n}]
        lake = AsyncLake()
        with patch('diagnostics.fancyclaw_publish.time.sleep') as sleep, redirect_stdout(io.StringIO()):
            receipt = stage_snapshot(lake, self.bundle, plan)
        self.assertTrue(receipt['persisted'])
        self.assertGreaterEqual(sleep.call_count, 2)
        self.assertEqual(set(lake.requests), {'/api/cli/ingest'})
        lake = AsyncLake()
        with redirect_stdout(io.StringIO()), self.assertRaisesRegex(RuntimeError, 'not complete'):
            stage_snapshot(lake, self.bundle, plan, wait_seconds=0)
        receipt = json.loads((self.bundle / 'staging-verification.json').read_text())
        self.assertFalse(receipt['persisted'])

    def test_account_tables_and_retry_ids_are_isolated_and_stable(self):
        before = json.loads((self.bundle / 'staging-request.json').read_text())
        after_plan = prepare(self.bundle, 'tongyu_fixture')
        after = json.loads((self.bundle / 'staging-request.json').read_text())
        self.assertEqual(before, after)
        self.assertEqual(self.plan, after_plan)
        for domain in ('gold', 'ops', 'eval'):
            sql = (self.bundle / ('publish-' + domain + '.sql')).read_text()
            destinations = re.findall(r'(?:CREATE TABLE IF NOT EXISTS|INSERT OVERWRITE TABLE) dl\.([a-z0-9_.]+)', sql)
            self.assertTrue(destinations)
            self.assertTrue(all(name.startswith(domain + '.tongyu_fixture_') for name in destinations))
        for invalid in ('fancyclaw', 'gold.ds_train_samples_v1', 'tongyu_x;DROP TABLE x', 'tongyu_../x'):
            with self.assertRaises(ValueError):
                prepare(self.bundle, invalid)

    def test_rejected_staging_records_prevent_workflow_creation(self):
        class RejectLake:
            def __init__(self):
                self.paths = []
            def request(self, method, path, **kwargs):
                self.paths.append(path)
                return {'accepted': 1, 'inserted': 1, 'invalid': 1}
        lake = RejectLake()
        with redirect_stdout(io.StringIO()), self.assertRaisesRegex(RuntimeError, 'rejected records'):
            publish(lake, self.bundle, self.plan)
        self.assertEqual(lake.paths, ['/api/cli/ingest'])

    def test_scheduler_placeholder_success_is_not_publication_success(self):
        plan = self.plan
        class PlaceholderLake:
            def request(self, method, path, **kwargs):
                if path == '/api/cli/ingest':
                    return {'inserted': plan['stage_rows'], 'invalid': 0}
                if path == '/api/designer/validate':
                    return {'ok': True}
                if path == '/api/ui/pipeline/create':
                    return {'id': 'own-pipeline'}
                if path == '/api/ui/pipeline/run':
                    return {'ok': True, 'instanceId': 1, 'scriptNote': '全是空转桩'}
                raise AssertionError(path)
            def query(self, sql):
                return [{'n': plan['stage_rows']}]
        with redirect_stdout(io.StringIO()), self.assertRaisesRegex(RuntimeError, 'placeholder scripts'):
            publish(PlaceholderLake(), self.bundle, self.plan)
        blocker = json.loads((self.bundle / 'publication-blocker.json').read_text())
        self.assertTrue(blocker['stage_upload_complete'])
        self.assertFalse(blocker['final_publication_complete'])

    def test_verification_requires_matching_contents_not_only_counts(self):
        plan, bundle = self.plan, self.bundle
        datasets = {}
        for source, destination in plan['targets'].items():
            datasets[destination] = [json.loads(line) for line in (bundle / (source + '.jsonl')).read_text().splitlines()]
        from tongyu_brain.fancyclaw_export import SCHEMA_FILE
        schemas = json.loads(SCHEMA_FILE.read_text())['tables']
        target_schemas = {destination: schemas[source] for source, destination in plan['targets'].items()}
        class FakeLake:
            corrupt = False
            wrong_type = False
            def query(self, sql):
                if 'FROM iceberg.information_schema.columns' in sql:
                    namespace = re.search("table_schema='([^']+)'", sql)[1]
                    name = re.search("table_name='([^']+)'", sql)[1]
                    columns = json.loads(json.dumps(target_schemas[namespace + '.' + name]))
                    if self.wrong_type:
                        columns[0]['type'] = 'bigint' if columns[0]['type'] != 'bigint' else 'varchar'
                    return columns
                target = sql.split('FROM iceberg.')[1].split()[0]
                if target == plan['staging']:
                    return [{'n': plan['stage_rows'], 'unique_events': plan['stage_rows']}]
                rows = json.loads(json.dumps(datasets[target]))
                if 'COUNT(*)' in sql:
                    return [{'n': len(rows)}]
                if self.corrupt and rows and 'messages' in rows[0]:
                    rows[0]['messages'] = '[]'
                return rows
        lake = FakeLake()
        with redirect_stdout(io.StringIO()):
            self.assertTrue(verify(lake, bundle, plan)['upload_completed'])
            lake.corrupt = True
            self.assertFalse(verify(lake, bundle, plan)['upload_completed'])
            lake.corrupt = False
            lake.wrong_type = True
            result = verify(lake, bundle, plan)
            self.assertFalse(result['upload_completed'])
            self.assertTrue(all(row['all_fields_match'] for row in result['tables'].values()))
            self.assertTrue(all(not row['schema_matches'] for row in result['tables'].values()))

    def test_timestamp_comparison_preserves_microseconds(self):
        columns = [{'name': 'time', 'type': 'timestamp(6) with time zone'}]
        a = canonical_row({'time': '2026-12-10T17:00:00.000001Z'}, columns)
        b = canonical_row({'time': '2026-12-10T17:00:00.000002Z'}, columns)
        same = canonical_row({'time': '2026-12-11T01:00:00.000001+08:00'}, columns)
        self.assertNotEqual(a, b)
        self.assertEqual(a, same)


if __name__ == '__main__':
    unittest.main()
