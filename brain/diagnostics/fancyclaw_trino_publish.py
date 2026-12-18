"""Publish a frozen FancyClaw account snapshot through authenticated Trino.

One publisher owns a target prefix. Existing matching tables are skipped;
different nonempty tables and unresolved mutation outcomes stop publication.
No source table is modified and no table location is copied from a template.
"""
import argparse
from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import time
from urllib.parse import urlsplit
import uuid

import httpx

from diagnostics.fancyclaw_publish import canonical_row, prepare, private_json, verify
from tongyu_brain.fancyclaw_export import SCHEMA_FILE, dumps, timestamp


class TrinoQueryError(RuntimeError):
    """A query reached a known terminal failure, rather than an unknown outcome."""


class TrinoClient:
    def __init__(self, origin, cookies, user, client=None, timeout=180):
        parsed = urlsplit(origin)
        if (parsed.scheme not in ('http', 'https') or not parsed.hostname or
                parsed.username or parsed.password or parsed.query or parsed.fragment or
                parsed.path not in ('', '/')):
            raise ValueError('Use a Trino HTTP(S) origin without credentials or paths')
        if not user or any(ord(c) < 33 or ord(c) == 127 for c in user):
            raise ValueError('An authenticated Trino username is required')
        self.origin = parsed.scheme + '://' + parsed.netloc
        self.user, self.timeout = user, timeout
        self.client = client or httpx.Client(timeout=httpx.Timeout(45, connect=10),
                                             trust_env=False, follow_redirects=False)
        self.client.headers.update({'X-Trino-User': user, 'X-Trino-Time-Zone': 'UTC',
                                    'X-Trino-Source': 'tongyu-fancyclaw-publication'})
        if cookies is not None:
            path = Path(cookies)
            if os.name == 'posix' and path.stat().st_mode & 0o077:
                raise ValueError('Trino cookies must be in a private file (chmod 600)')
            for cookie in json.loads(path.read_text()):
                self.client.cookies.set(**cookie)

    def _response(self, response):
        if response.status_code in (301, 302, 303, 307, 308, 401, 403):
            raise RuntimeError('Trino SSO session is missing, expired, or not authorised')
        response.raise_for_status()
        try:
            result = response.json()
        except ValueError:
            raise RuntimeError('Trino did not return a JSON query response') from None
        if not isinstance(result, dict) or not result.get('id'):
            raise RuntimeError('Invalid Trino query response')
        return result

    def execute(self, sql, on_submit=None):
        # Never automatically retry POST: an interrupted response can hide a commit.
        deadline = time.monotonic() + self.timeout
        page = self._response(self.client.post(self.origin + '/v1/statement',
                              content=sql.encode(), headers={'Content-Type': 'text/plain; charset=utf-8'}))
        query_id, columns, rows = page['id'], None, []
        if on_submit:
            on_submit(query_id)
        while True:
            if page['id'] != query_id:
                raise RuntimeError('Trino result changed query ID')
            if page.get('error'):
                error = page['error']
                raise TrinoQueryError(query_id + ': ' + str(error.get('errorName')) + ': ' +
                                      str(error.get('message'))[:1200])
            if page.get('columns') is not None:
                names = [c['name'] for c in page['columns']]
                if len(set(names)) != len(names) or columns is not None and columns != names:
                    raise RuntimeError('Trino result columns are ambiguous or changed')
                columns = names
            for row in page.get('data') or []:
                if columns is None or len(row) != len(columns):
                    raise RuntimeError('Trino result row does not match its columns')
                rows.append(dict(zip(columns, row)))
            if len(rows) >= 5000:
                raise RuntimeError('Result exceeds full-comparison limit')
            next_uri = page.get('nextUri')
            if not next_uri:
                return {'query_id': query_id, 'rows': rows, 'update_type': page.get('updateType'),
                        'update_count': page.get('updateCount')}
            parsed = urlsplit(next_uri)
            if (parsed.scheme + '://' + parsed.netloc != self.origin or parsed.username or
                    parsed.password or not parsed.path.startswith('/v1/statement/')):
                raise RuntimeError('Refusing a Trino result URI outside the authenticated gateway')
            if time.monotonic() >= deadline:
                raise RuntimeError('Trino query outcome is unknown after polling timeout: ' + query_id)
            page = self._response(self.client.get(next_uri))

    def query(self, sql):
        return self.execute(sql)['rows']


def literal(value):
    return "'" + str(value).replace("'", "''") + "'"


def ident(value):
    if not re.fullmatch('[a-z][a-z0-9_]*', value):
        raise ValueError('Unsafe SQL identifier')
    return '"' + value + '"'


def schema_columns(client, table):
    namespace, name = table.split('.')
    ident(namespace)
    ident(name)
    return client.query('SELECT column_name AS name, data_type AS type FROM iceberg.information_schema.columns '
                        'WHERE table_schema=' + literal(namespace) + ' AND table_name=' + literal(name) +
                        ' ORDER BY ordinal_position')


def trino_plan(bundle, prefix):
    plan = prepare(bundle, prefix)
    if not re.fullmatch('[a-f0-9]{64}', plan['batch_id']):
        raise ValueError('Invalid frozen snapshot hash')
    schemas = json.loads(SCHEMA_FILE.read_text())['tables']
    statements = {}
    for source, target in plan['targets'].items():
        columns = schemas[source]
        definitions, projections = [], []
        for column in columns:
            name, typ = column['name'], column['type']
            if typ not in ('varchar', 'bigint', 'integer', 'double', 'boolean', 'date',
                           'timestamp(6) with time zone'):
                raise ValueError('Unsupported contract type: ' + typ)
            definitions.append(ident(name) + ' ' + typ)
            value = 'json_extract_scalar(record_payload, ' + literal('$.' + name) + ')'
            if typ.startswith('timestamp'):
                value = 'from_iso8601_timestamp_nanos(' + value + ')'
            projections.append('CAST(' + value + ' AS ' + typ + ')')
        partitions = ['assigned_day']
        if source.startswith('gold.'):
            partitions.append('split')
        elif source.endswith('ds_eval_cases_v1'):
            partitions.append('stratum_id')
        elif source.endswith('ds_judge_scores_v1'):
            partitions.append('score_channel')
        create = ('CREATE TABLE IF NOT EXISTS iceberg.' + target + ' (' + ','.join(definitions) +
                  ") WITH (format='PARQUET', format_version=2, partitioning=ARRAY[" +
                  ','.join(literal(p) for p in partitions) + '])')
        insert = ('INSERT INTO iceberg.' + target + ' (' + ','.join(ident(c['name']) for c in columns) +
                  ') SELECT ' + ','.join(projections) + ' FROM iceberg.' + plan['staging'] +
                  ' WHERE batch_id=' + literal(plan['batch_id']) +
                  ' AND account_id=' + literal(plan['account_id']) + ' AND dataset_table=' + literal(source))
        statements[target] = {'create': create, 'insert': insert}
    plan['trino_statements'] = statements
    private_json(Path(bundle) / 'trino-plan.json', plan)
    return plan


def expected_rows(bundle, plan):
    schemas = json.loads(SCHEMA_FILE.read_text())['tables']
    result = {}
    for source, target in plan['targets'].items():
        rows = [json.loads(line) for line in (Path(bundle) / (source + '.jsonl')).read_text().splitlines()]
        if len(rows) != plan['expected_rows'][source] or len(rows) >= 5000:
            raise ValueError('Local row count differs from the frozen manifest')
        if any(set(row) != {c['name'] for c in schemas[source]} for row in rows):
            raise ValueError('Local row fields differ from the schema contract')
        result[target] = rows
    return schemas, result


def check_staging(client, bundle, plan):
    expected = json.loads((Path(bundle) / 'staging-request.json').read_text())['events']
    names = ('event_id', 'event_time', 'account_id', 'batch_id', 'dataset_table',
             'record_key', 'record_kind', 'record_payload')
    select = 'SELECT ' + ','.join(names) + ' FROM iceberg.' + plan['staging']
    where = ' WHERE batch_id=' + literal(plan['batch_id'])
    if len(expected) < 5000:
        actual = client.query(select + where + ' LIMIT 5000')
    else:
        actual, previous = [], ''
        while True:
            page = client.query(select + where + ' AND event_id>' + literal(previous) +
                                ' ORDER BY event_id LIMIT 1000')
            if not page:
                break
            ids = [row['event_id'] for row in page]
            if (len(page) > 1000 or ids != sorted(set(ids)) or ids[0] <= previous or
                    len(actual) + len(page) > plan['stage_rows']):
                raise RuntimeError('Staging pagination is inconsistent; no tables written')
            actual.extend(page)
            previous = ids[-1]
            if len(page) < 1000:
                break

    def signature(row):
        return dumps([row[k] for k in names if k != 'event_time'])

    if (len(actual) != plan['stage_rows'] or
            len({r['event_id'] for r in actual}) != plan['stage_rows'] or
            Counter(map(signature, actual)) != Counter(map(signature, expected))):
        raise RuntimeError('Staging does not exactly match the frozen account snapshot; no tables written')
    # The ingest envelope stores a UTC TIMESTAMP without zone and can truncate
    # fractions. This field is not used in the final-table projection: original
    # timestamps remain in the strictly compared record_payload. Report the
    # precision loss rather than claiming the entire envelope is unchanged.
    expected_times = {r['event_id']: timestamp(r['event_time']) for r in expected}
    precision_loss = 0
    for row in actual:
        value = str(row['event_time']).replace(' UTC', '+00:00')
        stored = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if stored.tzinfo is None:
            stored = stored.replace(tzinfo=timezone.utc)
        original = expected_times[row['event_id']]
        if stored != original:
            if stored != original.replace(microsecond=0):
                raise RuntimeError('Staging event time differs beyond envelope precision; no tables written')
            precision_loss += 1
    return {'rows': len(actual), 'unique_events': len({r['event_id'] for r in actual}),
            'all_payload_fields_match': True, 'all_fields_match': precision_loss == 0,
            'event_time_utc_second_matches': True, 'event_time_precision_loss_rows': precision_loss,
            'event_time_naive_storage_timezone': 'UTC',
            'content_sha256': hashlib.sha256(dumps(sorted(map(signature, actual))).encode()).hexdigest()}


def table_state(client, target, columns, expected):
    actual_schema = schema_columns(client, target)
    if not actual_schema:
        return 'missing'
    if actual_schema != columns:
        raise RuntimeError('Existing table schema differs: ' + target)
    n = client.query('SELECT COUNT(*) AS n FROM iceberg.' + target)[0]['n']
    if n >= 5000:
        raise RuntimeError('Existing table exceeds comparison limit: ' + target)
    names = ','.join(ident(c['name']) for c in columns)
    rows = client.query('SELECT ' + names + ' FROM iceberg.' + target + ' LIMIT 5000')
    if (n == len(expected) == len(rows) and
            Counter(canonical_row(r, columns) for r in rows) ==
            Counter(canonical_row(r, columns) for r in expected)):
        return 'matching'
    if n == 0 and not rows:
        return 'empty'
    raise RuntimeError('Existing table contains different data; publication refuses to replace it: ' + target)


@contextmanager
def publication_lock(bundle):
    # A single configured owner must also reserve each prefix across hosts/bundles.
    import fcntl
    path = Path(bundle) / 'trino-publication.lock'
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def publish_trino(client, bundle, plan):
    bundle = Path(bundle)
    journal = bundle / 'trino-publication'
    journal.mkdir(mode=0o700, exist_ok=True)
    with publication_lock(bundle):
        for path in journal.glob('*.json'):
            if json.loads(path.read_text()).get('state') in ('submitting', 'running', 'unknown'):
                raise RuntimeError('Resolve the previous query outcome before publishing again: ' + path.name)
        actor = client.query('SELECT current_user AS actor')
        if actor != [{'actor': client.user}]:
            raise RuntimeError('Trino query identity differs from the requested authenticated user')
        schemas, datasets = expected_rows(bundle, plan)
        staging = check_staging(client, bundle, plan)
        # Check all contracts and existing destinations before the first mutation.
        states = {}
        for source, target in plan['targets'].items():
            if schema_columns(client, source) != schemas[source]:
                raise RuntimeError('Live source schema differs from the contract: ' + source)
            states[target] = table_state(client, target, schemas[source], datasets[target])
        private_json(bundle / 'trino-preflight.json', {'checked_at': datetime.now(timezone.utc).isoformat(),
                     'actor': client.user, 'staging': staging, 'target_states': states})

        def mutate(target, kind):
            sql = plan['trino_statements'][target][kind]
            path = journal / (uuid.uuid4().hex + '.json')
            entry = {'target': target, 'kind': kind, 'state': 'submitting', 'query_id': None,
                     'submitted_at': datetime.now(timezone.utc).isoformat(),
                     'sql_sha256': hashlib.sha256(sql.encode()).hexdigest()}
            private_json(path, entry)

            def submitted(query_id):
                entry.update(state='running', query_id=query_id)
                private_json(path, entry)

            try:
                result = client.execute(sql, on_submit=submitted)
            except Exception as error:
                entry.update(state='failed' if isinstance(error, TrinoQueryError) else 'unknown',
                             error_type=type(error).__name__)
                private_json(path, entry)
                raise
            entry.update(state='completed', query_id=result['query_id'], update_count=result.get('update_count'))
            private_json(path, entry)

        changed, skipped = [], []
        for source, target in plan['targets'].items():
            state = table_state(client, target, schemas[source], datasets[target])
            if state == 'missing':
                mutate(target, 'create')
                changed.append(target)
                state = table_state(client, target, schemas[source], datasets[target])
            if state == 'empty' and datasets[target]:
                mutate(target, 'insert')
                if target not in changed:
                    changed.append(target)
            elif state == 'matching' and target not in changed:
                skipped.append(target)
        receipt = verify(client, bundle, plan)
        receipt.update(engine='trino', actor=client.user, changed_tables=changed, skipped_tables=skipped)
        private_json(bundle / 'trino-verification.json', receipt)
        return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--bundle', type=Path, required=True)
    parser.add_argument('--prefix', required=True)
    parser.add_argument('--action', choices=('prepare', 'publish', 'verify'), default='prepare')
    parser.add_argument('--trino-origin')
    parser.add_argument('--trino-user')
    parser.add_argument('--cookies', type=Path)
    args = parser.parse_args()
    plan = trino_plan(args.bundle, args.prefix)
    if args.action == 'prepare':
        print(dumps({'batch_id': plan['batch_id'], 'targets': plan['targets'],
                     'plan': str(args.bundle / 'trino-plan.json')}))
        return
    if not all((args.trino_origin, args.trino_user, args.cookies)):
        parser.error('publish and verify require trino-origin, trino-user and cookies')
    client = TrinoClient(args.trino_origin, args.cookies, args.trino_user)
    try:
        result = (publish_trino(client, args.bundle, plan) if args.action == 'publish'
                  else verify(client, args.bundle, plan))
        print(dumps(result))
        if not result['upload_completed']:
            raise SystemExit(1)
    finally:
        client.client.close()


if __name__ == '__main__':
    main()
