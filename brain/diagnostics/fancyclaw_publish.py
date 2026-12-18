"""Publish a converted Tongyu snapshot through staging and designer split nodes.

Only creates account-prefixed tables. SSO cookies are read from a private file;
passwords and access tokens are never embedded in saved workflow definitions.
"""
import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import time

import httpx

from tongyu_brain.fancyclaw_export import SCHEMA_FILE, dumps, timestamp


def private_json(path, value):
    path = Path(path)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n')
    path.chmod(0o600)


class LakeClient:
    def __init__(self, origin, cookies):
        self.client = httpx.Client(base_url=origin, timeout=90, follow_redirects=False, trust_env=False)
        for cookie in json.loads(Path(cookies).read_text()):
            self.client.cookies.set(**cookie)

    def request(self, method, path, **kwargs):
        response = self.client.request(method, path, **kwargs)
        if response.status_code in (301, 302, 303, 307, 308, 401):
            raise RuntimeError('Lake SSO session is missing or expired')
        response.raise_for_status()
        result = response.json()
        if result.get('ok') is False or result.get('error'):
            raise RuntimeError(str(result.get('error') or result.get('reason') or result)[:2400])
        return result

    def query(self, sql):
        result = self.request('POST', '/api/dataset/query', json={'sql': sql})
        return [dict(zip(result['columns'], row)) if isinstance(row, list) else row
                for row in result['rows']]


def prepare(bundle, prefix):
    if not re.fullmatch(r'tongyu_[a-z][a-z0-9_]{0,40}', prefix):
        raise ValueError('Use a dedicated tongyu_<account> prefix')
    bundle = Path(bundle)
    manifest = json.loads((bundle / 'manifest.json').read_text())
    schemas = json.loads(SCHEMA_FILE.read_text())['tables']
    batch = manifest['source_snapshot_id'].split(':', 1)[1]
    staging = 'silver.' + prefix + '_import_v1'
    targets = {table: table.split('.')[0] + '.' + prefix + '_' + table.split('.')[1].removeprefix('ds_')
               for table in schemas}
    events = []

    def add(dataset, key, payload, kind, when=None):
        event_id = hashlib.sha256((batch + ':' + dataset + ':' + str(key)).encode()).hexdigest()
        events.append({'event_id': event_id, 'event_time': when or manifest['snapshot_as_of'],
                       'account_id': manifest['account_id'], 'batch_id': batch,
                       'dataset_table': dataset, 'record_key': str(key),
                       'record_kind': kind, 'record_payload': dumps(payload)})

    for i, line in enumerate((bundle / 'redacted-source.jsonl').read_text().splitlines()):
        row = json.loads(line)
        add('raw', str(i), row, row['record_type'],
            row['data'].get('timestamp') or row['data'].get('created_at'))
    for table in schemas:
        for i, line in enumerate((bundle / (table + '.jsonl')).read_text().splitlines()):
            row = json.loads(line)
            key = row.get('sample_id') or row.get('case_id') or row.get('score_id') or row.get('eval_unit_id') or row.get('batch_id') or str(i)
            add(table, key, row, 'dataset_row', row.get('event_time'))
    if len({event['event_id'] for event in events}) != len(events):
        raise ValueError('Duplicate staging event IDs')
    spark_types = {'varchar': 'STRING', 'bigint': 'BIGINT', 'double': 'DOUBLE',
                   'boolean': 'BOOLEAN', 'date': 'DATE', 'integer': 'INT',
                   'timestamp(6) with time zone': 'TIMESTAMP'}
    sql_by_schema = {}
    for domain in ('gold', 'ops', 'eval'):
        statements = ['SET spark.sql.session.timeZone=UTC',
                      'SET spark.sql.sources.partitionOverwriteMode=static']
        for table, columns in schemas.items():
            if not table.startswith(domain + '.'):
                continue
            target = targets[table]
            partitions = ['assigned_day']
            if domain == 'gold':
                partitions.append('split')
            elif table.endswith('ds_eval_cases_v1'):
                partitions.append('stratum_id')
            elif table.endswith('ds_judge_scores_v1'):
                partitions.append('score_channel')
            statements.append('CREATE TABLE IF NOT EXISTS dl.' + target +
                ' USING iceberg PARTITIONED BY (' + ','.join(partitions) +
                ') AS SELECT * FROM dl.' + table + ' WHERE 1=0')
            struct = 'STRUCT<' + ','.join(c['name'] + ':' + spark_types[c['type']] for c in columns) + '>'
            selection = ','.join('p.`' + c['name'] + '`' for c in columns)
            statements.append('INSERT OVERWRITE TABLE dl.' + target + ' SELECT ' + selection +
                " FROM (SELECT from_json(record_payload, '" + struct + "') AS p FROM dl." + staging +
                " WHERE batch_id='" + batch + "' AND dataset_table='" + table + "') AS decoded")
        sql_by_schema[domain] = ';\n'.join(statements) + ';\n'
    source_columns = ['event_id', 'event_time', 'account_id', 'batch_id', 'dataset_table',
                      'record_key', 'record_kind', 'record_payload']
    nodes = [{'id': 'source', 'name': '读取 Tongyu 账号快照', 'type': 'source', 'x': 30, 'y': 160,
              'params': {'sourceKind': 'iceberg', 'sourceTables': staging,
                         'sourceColumns': ','.join(source_columns)}}]
    for i, domain in enumerate(('gold', 'ops', 'eval')):
        nodes.append({'id': domain, 'name': '构建 Tongyu ' + domain + ' 数据集',
                      'type': 'split', 'x': 310, 'y': 30 + i * 150,
                      'params': {'sourceSchema': 'silver', 'sourceTables': staging,
                                 'sourceColumns': ','.join(source_columns), 'targetSchema': domain,
                                 'sparkSql': sql_by_schema[domain]}})
    checks = ['(SELECT COUNT(*) FROM iceberg.' + target + ')=' + str(manifest['output_rows'][table])
              for table, target in targets.items()]
    nodes.append({'id': 'quality', 'name': '核对七表行数', 'type': 'quality', 'x': 610, 'y': 160,
                  'params': {'checkScope': 'lake', 'checkMode': 'sql', 'tables': ','.join(targets.values()),
                             'rule': 'SELECT ' + ' AND '.join(checks) + ' AS passed',
                             'threshold': '100', 'onFail': '阻断'}})
    pipeline = {'name': prefix + ' 账号快照四域入湖 ' + batch[:12], 'type': '域切分',
                'schedule': '手动', 'desc': 'Tongyu account snapshot; source=' + manifest['account_id'] +
                '; snapshot=' + manifest['source_snapshot_id'] + '; no model calls or generated scores.',
                'nodes': nodes, 'edges': [['source', d] for d in ('gold', 'ops', 'eval')] +
                [[d, 'quality'] for d in ('gold', 'ops', 'eval')]}
    plan = {'source': prefix.replace('_', '-'), 'staging': staging, 'batch_id': batch,
            'account_id': manifest['account_id'], 'stage_rows': len(events),
            'targets': targets, 'expected_rows': manifest['output_rows'], 'pipeline': pipeline}
    private_json(bundle / 'publish-plan.json', plan)
    private_json(bundle / 'staging-request.json', {'source': plan['source'], 'target': staging,
                                                 'events': events, 'auto_sink': True})
    for domain, sql in sql_by_schema.items():
        path = bundle / ('publish-' + domain + '.sql')
        path.write_text(sql)
        path.chmod(0o600)
    return plan


def canonical_row(row, columns):
    normalized = []
    for column in columns:
        value = row[column['name']]
        if value is not None:
            typ = column['type']
            if typ.startswith('timestamp'):
                value = timestamp(str(value).replace(' UTC', '+00:00')).isoformat(timespec='microseconds')
            elif typ in ('bigint', 'integer'):
                value = int(value)
            elif typ == 'double':
                value = float(value)
        normalized.append(value)
    return dumps(normalized)


def staging_batches(payload, max_bytes=4 * 1024 * 1024, max_events=20000):
    """Bound request sizes without changing frozen event IDs or their content."""
    if not 1024 <= max_bytes <= 10 * 1024 * 1024 or not 1 <= max_events <= 20000:
        raise ValueError('Invalid staging batch limits')
    base = {k: v for k, v in payload.items() if k != 'events'}
    overhead = len(dumps({**base, 'events': []}).encode())
    chunks, current, size = [], [], overhead
    for event in payload['events']:
        event_size = len(dumps(event).encode())
        if overhead + event_size > max_bytes:
            raise ValueError('One staging event exceeds the request size limit')
        extra = event_size + int(bool(current))
        if current and (len(current) >= max_events or size + extra > max_bytes):
            chunks.append({**base, 'events': current})
            current, size, extra = [], overhead, event_size
        current.append(event)
        size += extra
    if current:
        chunks.append({**base, 'events': current})
    return chunks


def stage_snapshot(lake, bundle, plan, max_bytes=4 * 1024 * 1024,
                   wait_seconds=1800, poll_seconds=5):
    """Queue this frozen target, then wait for its asynchronous Iceberg sink.

    The SSO CLI ingest route only acknowledges staging. Its auto_sink field
    does not flush Iceberg; the platform's background consumer does that.
    Never call the global manual sink to accelerate an account publication.
    """
    bundle = Path(bundle)
    if (not re.fullmatch(r'silver\.tongyu_[a-z][a-z0-9_]{0,40}_import_v1', plan['staging']) or
            not re.fullmatch(r'[a-f0-9]{64}', plan['batch_id']) or
            wait_seconds < 0 or not 0 < poll_seconds <= 30):
        raise ValueError('Invalid frozen target or persistence wait limits')
    payload = json.loads((bundle / 'staging-request.json').read_text())
    if (payload['target'] != plan['staging'] or len(payload['events']) != plan['stage_rows'] or
            len({e['event_id'] for e in payload['events']}) != plan['stage_rows'] or
            any(e['account_id'] != plan['account_id'] or e['batch_id'] != plan['batch_id'] for e in payload['events'])):
        raise ValueError('Frozen staging request differs from its account plan')
    chunks = staging_batches(payload, max_bytes=max_bytes)
    receipts = bundle / 'staging-chunks'
    receipts.mkdir(mode=0o700, exist_ok=True)
    completed = []
    for index, chunk in enumerate(chunks):
        request_hash = hashlib.sha256(dumps(chunk).encode()).hexdigest()
        path = receipts / (request_hash + '.json')
        receipt = {'request_sha256': request_hash, 'events': len(chunk['events']),
                   'state': 'submitting', 'target': plan['staging'], 'attempted_at': datetime.now(timezone.utc).isoformat()}
        private_json(path, receipt)
        response = lake.request('POST', '/api/cli/ingest', json=chunk)
        n = len(chunk['events'])
        if (response.get('invalid', 0) or response.get('accepted', n) != n or
                response.get('inserted', 0) + response.get('duplicates', 0) != n):
            receipt.update(state='rejected', response=response)
            private_json(path, receipt)
            raise RuntimeError('Staging rejected records in chunk ' + str(index + 1))
        receipt.update(state='accepted', response=response)
        private_json(path, receipt)
        completed.append(request_hash)
        print('staging_chunk', index + 1, 'of', len(chunks), 'events', n, flush=True)
    deadline, previous = time.monotonic() + wait_seconds, None
    namespace, table = plan['staging'].split('.')
    exists = False
    while True:
        if not exists:
            exists = bool(lake.query('SELECT table_name FROM iceberg.information_schema.tables '
                "WHERE table_schema='" + namespace + "' AND table_name='" + table + "'"))
        count = (lake.query('SELECT COUNT(*) AS n, COUNT(DISTINCT event_id) AS unique_events FROM iceberg.' +
                           plan['staging'] + " WHERE batch_id='" + plan['batch_id'] + "'")[0]
                 if exists else {'n': 0, 'unique_events': 0})
        persisted = count['n'] == count['unique_events'] == plan['stage_rows']
        result = {'target': plan['staging'], 'batch_id': plan['batch_id'], 'events': count['n'],
                  'unique_events': count['unique_events'], 'chunks': completed, 'persisted': persisted}
        private_json(bundle / 'staging-verification.json', result)
        if persisted:
            return result
        if count['n'] > plan['stage_rows'] or count['n'] != count['unique_events']:
            raise RuntimeError('Staging has unexpected or duplicate records; no final tables written')
        if count['n'] != previous:
            print('staging_persisted', count['n'], 'of', plan['stage_rows'], flush=True)
            previous = count['n']
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise RuntimeError('Staging persistence is not complete; reuse the frozen snapshot to retry')
        time.sleep(min(poll_seconds, remaining))


def verify(lake, bundle, plan):
    schemas = json.loads(SCHEMA_FILE.read_text())['tables']
    result = {}
    for table, target in plan['targets'].items():
        columns = schemas[table]
        namespace, name = target.split('.', 1)
        actual_schema = lake.query(
            "SELECT column_name AS name, data_type AS type FROM iceberg.information_schema.columns "
            "WHERE table_schema='" + namespace + "' AND table_name='" + name + "' ORDER BY ordinal_position")
        schema_matches = actual_schema == columns
        names = ','.join('"' + c['name'] + '"' for c in columns)
        actual = lake.query('SELECT ' + names + ' FROM iceberg.' + target + ' LIMIT 5000')
        expected = [json.loads(line) for line in (Path(bundle) / (table + '.jsonl')).read_text().splitlines()]
        actual_count = lake.query('SELECT COUNT(*) AS n FROM iceberg.' + target)[0]['n']
        # Compare every field in every row, including NULL, timestamps, and JSON strings.
        equal = (len(expected) < 5000 and actual_count == len(expected) and
                 Counter(canonical_row(r, columns) for r in actual) ==
                 Counter(canonical_row(r, columns) for r in expected))
        result[target] = {'expected': len(expected), 'actual': actual_count,
                          'schema_matches': schema_matches, 'all_fields_match': equal}
        print('verified', target, result[target], flush=True)
        if not equal or not schema_matches:
            private_json(Path(bundle) / ('mismatch-' + target + '.json'), {
                'expected_schema': columns, 'actual_schema': actual_schema,
                'expected': expected, 'actual': actual})
    stage_count = lake.query('SELECT COUNT(*) AS n, COUNT(DISTINCT event_id) AS unique_events FROM iceberg.' +
                            plan['staging'] + " WHERE batch_id='" + plan['batch_id'] + "'")[0]
    receipt = {'verified_at': datetime.now(timezone.utc).isoformat(), 'batch_id': plan['batch_id'],
               'account_id': plan['account_id'], 'staging': stage_count, 'tables': result,
               'upload_completed': all(r['schema_matches'] and r['all_fields_match'] for r in result.values()) and
                   stage_count['n'] == plan['stage_rows'] == stage_count['unique_events']}
    private_json(Path(bundle) / 'verification.json', receipt)
    return receipt


def publish(lake, bundle, plan):
    bundle = Path(bundle)
    payload = json.loads((bundle / 'staging-request.json').read_text())
    if len(dumps(payload).encode('utf-8')) > 10 * 1024 * 1024 or len(payload['events']) > 20000:
        raise ValueError('Snapshot exceeds one-batch limits; split the input before publishing')
    receipt = lake.request('POST', '/api/cli/ingest', json=payload)
    private_json(bundle / 'staging-receipt.json', receipt)
    print('staging_receipt', {k: v for k, v in receipt.items() if k in
                            ('inserted', 'duplicates', 'invalid', 'accepted', 'target')}, flush=True)
    if receipt.get('invalid', 0):
        raise RuntimeError('Staging rejected records; no workflow has been submitted')
    deadline = time.monotonic() + 600
    while True:
        try:
            count = lake.query('SELECT COUNT(*) AS n FROM iceberg.' + plan['staging'] +
                               " WHERE batch_id='" + plan['batch_id'] + "'")[0]['n']
        except (httpx.HTTPError, RuntimeError):
            count = None
        if count == plan['stage_rows']:
            break
        if time.monotonic() > deadline:
            raise RuntimeError('Staging was accepted but Iceberg persistence has not been verified')
        print('waiting_for_staging', count, 'expected', plan['stage_rows'], flush=True)
        time.sleep(10)
    preflight = lake.request('POST', '/api/designer/validate', json={
        'nodes': plan['pipeline']['nodes'], 'edges': plan['pipeline']['edges']})
    private_json(bundle / 'preflight.json', preflight)
    created = lake.request('POST', '/api/ui/pipeline/create', json=plan['pipeline'])
    private_json(bundle / 'pipeline-receipt.json', created)
    print('pipeline_created', {k: v for k, v in created.items() if k in ('id', 'dsWorkflow', 'dsOnline')}, flush=True)
    run = lake.request('POST', '/api/ui/pipeline/run', json={'id': created['id']})
    private_json(bundle / 'run-receipt.json', run)
    print('pipeline_started', run, flush=True)
    if '全是空转桩' in str(run.get('scriptNote') or ''):
        private_json(bundle / 'publication-blocker.json', {
            'reason': 'generic_split_has_no_write_executor',
            'stage_upload_complete': True, 'final_publication_complete': False,
            'pipeline_id': created['id'], 'instance_id': run.get('instanceId'),
            'server_message': run['scriptNote'],
            'next_step': 'Execute publish-gold.sql, publish-ops.sql, publish-eval.sql with authorized Spark access, then run --action verify.'})
        raise RuntimeError('Staging is persisted, but the scheduler only ran placeholder scripts; final tables are not published')
    return run


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--bundle', type=Path, required=True)
    parser.add_argument('--prefix', required=True)
    parser.add_argument('--origin', default='http://81.70.241.197:31986')
    parser.add_argument('--cookies', type=Path)
    parser.add_argument('--action', choices=['prepare', 'stage', 'publish', 'verify'], default='prepare')
    args = parser.parse_args()
    plan = prepare(args.bundle, args.prefix)
    if args.action == 'prepare':
        print(dumps({k: v for k, v in plan.items() if k != 'pipeline'}))
        return
    if not args.cookies:
        parser.error('--cookies is required for publish and verify')
    lake = LakeClient(args.origin, args.cookies)
    try:
        result = (stage_snapshot(lake, args.bundle, plan) if args.action == 'stage' else
                  publish(lake, args.bundle, plan) if args.action == 'publish' else verify(lake, args.bundle, plan))
        if args.action == 'verify' and not result['upload_completed']:
            raise SystemExit(1)
    finally:
        lake.client.close()


if __name__ == '__main__':
    main()
