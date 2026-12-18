"""Continuously publish account-isolated FancyClaw tables from read-only snapshots.

One process owns the live namespace. Every changed date is replaced by one
atomic Iceberg MERGE, preserving duplicates and leaving other dates untouched.
Frozen historical tables and native Brain archive cursors are never modified.
"""
import argparse
from collections import Counter
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import tempfile
import time
import uuid

import httpx

from diagnostics.fancyclaw_accounts import read_account_records
from diagnostics.fancyclaw_publish import canonical_row
from diagnostics.fancyclaw_trino_publish import TrinoClient, TrinoQueryError, ident, literal, schema_columns
from .accounts import AccountRegistry
from .agent_platform_client import origin
from .fancyclaw_export import SCHEMA_FILE, convert, dumps, timestamp
from .lake_sso import LakeSso


LOG = logging.getLogger('tongyu.fancyclaw')
CONFIG_NAME = 'fancyclaw-live.json'
LIVE_POLICY = 'tongyu-live-v1'
STAGING = 'silver.tongyu_fancyclaw_live_rows_v1'
STAGE_FIELDS = ('event_id', 'account_id', 'batch_id', 'dataset_table', 'record_key', 'record_payload')
SCHEMAS = json.loads(SCHEMA_FILE.read_text())['tables']
HEX = re.compile(r'[a-f0-9]{32}')


def now():
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds')


def sha(value):
    return hashlib.sha256(value.encode()).hexdigest()


def atomic_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix='.' + path.name + '-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w') as f:
            f.write(dumps(value) + '\n')
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def private_read(path):
    path = Path(path)
    if path.is_symlink() or not path.is_file() or path.stat().st_mode & 0o077:
        raise ValueError('Live publisher configuration and state must be private regular files')
    return json.loads(path.read_text())


def load_config(path):
    cfg = private_read(path)
    if set(cfg) != {'accounts_root', 'identity_origin', 'lake_origin', 'trino_origin',
                    'username', 'password', 'interval_seconds', 'verify_interval_seconds'}:
        raise ValueError('Invalid live publisher configuration')
    for k in ('identity_origin', 'lake_origin', 'trino_origin'):
        cfg[k] = origin(cfg[k])
    if (not isinstance(cfg['username'], str) or not cfg['username'] or
            not isinstance(cfg['password'], str) or not cfg['password'] or
            not 10 <= cfg['interval_seconds'] <= 3600 or
            not cfg['interval_seconds'] <= cfg['verify_interval_seconds'] <= 86400):
        raise ValueError('Invalid live publisher identity or interval')
    cfg['accounts_root'] = str(Path(cfg['accounts_root']).resolve())
    if not (Path(cfg['accounts_root']) / 'accounts.sqlite3').is_file():
        raise ValueError('The account registry must already exist')
    return cfg


def targets_for(account_id):
    if not HEX.fullmatch(account_id):
        raise ValueError('Invalid account ID')
    return {t: t.split('.')[0] + '.tongyu_u' + account_id + '_live_' +
            t.split('.')[1].removeprefix('ds_') for t in SCHEMAS}


def semantic(row):
    row = dict(row)
    row.pop('frozen_snapshot_id', None)
    if row.get('lineage'):
        lineage = json.loads(row['lineage'])
        lineage.pop('source_snapshot_id', None)
        row['lineage'] = dumps(lineage)
    return dumps(row)


def build_snapshot(account_id, records, previous=None):
    """Freeze one batch; retain unchanged lineage and stable daily metric IDs."""
    previous = previous or {}
    source_hash = sha(dumps(records))
    policy = LIVE_POLICY + ':' + sha(dumps(SCHEMAS))
    # A -> B -> A needs a new staging namespace: the partitions replaced on
    # returning to A can differ from those staged during the first A batch.
    if previous.get('source_hash') == source_hash and previous.get('policy') == policy:
        batch = previous['batch_id']
    else:
        identity = account_id + ':' + policy + ':' + source_hash
        if previous.get('batch_id'):
            identity += ':after:' + previous['batch_id']
        batch = sha(identity)
    if records:
        tables, report, _, lineage = convert(records, 'sha256:' + source_hash)
    else:
        tables = {t: [] for t in SCHEMAS}
        report, lineage = {'account_id': account_id, 'source_records': 0}, []
    rows, changed = {}, {}
    key_fields = {'gold.ds_test_samples_v1': 'sample_id', 'gold.ds_train_samples_v1': 'sample_id',
        'ops.ds_feedback_cases_v1': 'case_id', 'eval.ds_eval_cases_v1': 'eval_unit_id',
        'eval.ds_judge_scores_v1': 'score_id'}
    for table, values in tables.items():
        indexed = {}
        for i, value in enumerate(values):
            value = dict(value)
            if table == 'ops.ds_run_facts_v1':
                key = lineage[i]['trace_id']
            elif table == 'ops.ds_run_metrics_v1':
                day = value['assigned_day']
                key = day
                value['batch_id'] = sha(account_id + ':' + LIVE_POLICY + ':' + day)
                value['snapshot_as_of'] = max(timestamp(r['event_time']) for r in lineage
                    if r['assigned_day'] == day).isoformat(timespec='microseconds')
            else:
                key = value[key_fields[table]]
            if key in indexed:
                raise ValueError('Duplicate live source identity')
            old = previous.get('rows', {}).get(table, {}).get(key)
            indexed[key] = old if old is not None and semantic(old) == semantic(value) else value
        old = previous.get('rows', {}).get(table, {})
        days = set()
        for key in set(old) | set(indexed):
            if old.get(key) != indexed.get(key):
                for value in (old.get(key), indexed.get(key)):
                    if value is not None:
                        days.add(value['assigned_day'])
        rows[table] = indexed
        changed[table] = sorted(days, key=lambda d: d or '')
    return {'account_id': account_id, 'policy': policy, 'source_hash': source_hash, 'batch_id': batch,
            'rows': rows, 'changed_days': changed, 'targets': targets_for(account_id), 'report': report,
            'operations': {}, 'registered': list(previous.get('registered', [])), 'created_at': now()}


def create_sql(target, columns, partitions):
    schema, name = target.split('.')
    ident(schema)
    ident(name)
    return ('CREATE TABLE IF NOT EXISTS iceberg.' + target + ' (' +
        ','.join(ident(c['name']) + ' ' + c['type'] for c in columns) +
        ") WITH (format='PARQUET',format_version=2,partitioning=ARRAY[" +
        ','.join(literal(p) for p in partitions) + '])')


def partition_merge_sql(target, table, columns, batch):
    """A single source tombstone per date deletes old rows; new rows never match.

    This preserves two different source operations with identical fact values,
    and avoids a visible DELETE/INSERT gap or a full-table overwrite.
    """
    days = batch['changed_days'][table]
    if not days:
        return None
    aid, bid = batch['account_id'], batch['batch_id']
    tombstones = []
    nulls = ','.join('CAST(NULL AS ' + c['type'] + ') AS ' + ident(c['name']) for c in columns)
    for day in days:
        tombstones.append('SELECT ' + nulls + ',CAST(' + ('NULL' if day is None else literal(day)) +
                          ' AS date) AS __replace_day,true AS __delete')
    projections = []
    for c in columns:
        value = 'json_extract_scalar(record_payload,' + literal('$.' + c['name']) + ')'
        if c['type'].startswith('timestamp'):
            value = 'from_iso8601_timestamp_nanos(' + value + ')'
        projections.append('CAST(' + value + ' AS ' + c['type'] + ') AS ' + ident(c['name']))
    selection = ('SELECT ' + ','.join(projections) + ',CAST(NULL AS date) AS __replace_day,false AS __delete '
        'FROM iceberg.' + STAGING + ' WHERE account_id=' + literal(aid) +
        ' AND batch_id=' + literal(bid) + ' AND dataset_table=' + literal(table))
    names = ','.join(ident(c['name']) for c in columns)
    return ('MERGE INTO iceberg.' + target + ' t USING (' + ' UNION ALL '.join(tombstones + [selection]) +
        ') s ON s.__delete AND t.assigned_day IS NOT DISTINCT FROM s.__replace_day '
        'WHEN MATCHED AND s.__delete THEN DELETE '
        'WHEN NOT MATCHED AND NOT s.__delete THEN INSERT (' + names + ') VALUES (' +
        ','.join('s.' + ident(c['name']) for c in columns) + ')')


def staging_events(batch):
    events = []
    for table, rows in batch['rows'].items():
        for key, row in sorted(rows.items()):
            if row['assigned_day'] in batch['changed_days'][table]:
                events.append({'event_id': sha(batch['batch_id'] + ':' + table + ':' + key),
                    'account_id': batch['account_id'], 'batch_id': batch['batch_id'],
                    'dataset_table': table, 'record_key': key, 'record_payload': dumps(row)})
    return events


def stage_sql(events):
    values = ','.join('(' + ','.join(literal(e[k]) for k in STAGE_FIELDS) + ')' for e in events)
    names = ','.join(STAGE_FIELDS)
    return ('MERGE INTO iceberg.' + STAGING + ' t USING (VALUES ' + values + ') s(' + names +
        ') ON t.event_id=s.event_id WHEN NOT MATCHED THEN INSERT (' + names + ') VALUES (' +
        ','.join('s.' + k for k in STAGE_FIELDS) + ')')


def stage_chunks(events, max_bytes=512 * 1024):
    chunks, current = [], []
    for event in events:
        if len(stage_sql([event]).encode()) > max_bytes:
            raise ValueError('One converted row exceeds the configured SQL batch size')
        if current and (len(current) >= 100 or len(stage_sql(current + [event]).encode()) > max_bytes):
            chunks.append(current)
            current = []
        current.append(event)
    if current:
        chunks.append(current)
    return chunks


def read_table(client, target, columns):
    """Pin one Iceberg snapshot while comparing every field on every page."""
    schema, name = target.split('.')
    ident(schema)
    ident(name)
    versions = client.query('SELECT snapshot_id FROM iceberg.' + ident(schema) + '."' + name +
                            '$snapshots" ORDER BY committed_at DESC,snapshot_id DESC LIMIT 1')
    source = 'iceberg.' + target
    if versions:
        source += ' FOR VERSION AS OF ' + str(int(versions[0]['snapshot_id']))
    n = client.query('SELECT COUNT(*) AS n FROM ' + source)[0]['n']
    names = ','.join(ident(c['name']) for c in columns)
    rows = []
    for offset in range(0, n, 1000):
        page = client.query('SELECT ' + names + ' FROM ' + source + ' ORDER BY ' + names +
                            ' OFFSET ' + str(offset) + ' LIMIT 1000')
        if len(page) != min(1000, n - offset):
            raise RuntimeError('Pinned table pagination returned an incomplete page')
        rows.extend(page)
    return rows


class MutationPending(RuntimeError):
    pass


class TrinoLiveSink:
    def __init__(self, trino, http, lake_origin):
        self.trino, self.http, self.lake_origin = trino, http, lake_origin

    def mutate(self, sql, batch, save):
        key = sha(sql)
        operations = batch['operations']
        old = operations.get(key)
        if old and old['state'] == 'completed':
            return
        if old and old['state'] in ('submitting', 'unknown', 'running'):
            rows = self.trino.query('SELECT query_id,state FROM system.runtime.queries WHERE source=' +
                                    literal(old['source']))
            if any(r['state'] not in ('FINISHED', 'FAILED') for r in rows):
                raise MutationPending('The previous idempotent mutation is still running')
            if rows and all(r['state'] == 'FINISHED' for r in rows):
                old['state'] = 'completed'
                save()
                return
            if not rows and time.time() - old['attempted_at'] < 90:
                raise MutationPending('Waiting to resolve the previous mutation outcome')
            # No active query may overlap a new logical batch. Replaying this
            # frozen batch is safe: all three SQL mutations are idempotent.
        source = 'tongyu-fancyclaw-live:' + uuid.uuid4().hex
        entry = {'state': 'submitting', 'source': source, 'query_id': None, 'attempted_at': time.time()}
        operations[key] = entry
        save()
        headers = self.trino.client.headers
        before = headers.get('X-Trino-Source')
        headers['X-Trino-Source'] = source

        def submitted(query_id):
            entry.update(state='running', query_id=query_id)
            save()

        try:
            self.trino.execute(sql, on_submit=submitted)
        except Exception as error:
            entry['state'] = 'failed' if isinstance(error, (TrinoQueryError, httpx.ConnectError, httpx.ConnectTimeout)) else 'unknown'
            entry['error_type'] = type(error).__name__
            save()
            raise
        finally:
            if before is None:
                headers.pop('X-Trino-Source', None)
            else:
                headers['X-Trino-Source'] = before
        entry['state'] = 'completed'
        save()

    def ensure_schema(self, target, columns, partitions, batch, save):
        actual = schema_columns(self.trino, target)
        if not actual:
            self.mutate(create_sql(target, columns, partitions), batch, save)
            actual = schema_columns(self.trino, target)
        if actual != columns:
            raise RuntimeError('Live destination schema differs from the frozen field contract')

    def upload(self, events, batch, save):
        for chunk in stage_chunks(events):
            self.mutate(stage_sql(chunk), batch, save)

    def publish(self, batch, save):
        actor = self.trino.query('SELECT current_user AS actor')
        if actor != [{'actor': self.trino.user}]:
            raise RuntimeError('Live publisher query identity differs from SSO identity')
        # Validate every destination and template before the first data write.
        for table, columns in SCHEMAS.items():
            if schema_columns(self.trino, table) != columns:
                raise RuntimeError('Live FancyClaw template schema has changed')
            actual = schema_columns(self.trino, batch['targets'][table])
            if actual and actual != columns:
                raise RuntimeError('Live destination schema has changed')
        stage_columns = [{'name': k, 'type': 'varchar'} for k in STAGE_FIELDS]
        self.ensure_schema(STAGING, stage_columns, ['account_id'], batch, save)
        events = staging_events(batch)
        self.upload(events, batch, save)
        actual = []
        offset = 0
        while True:
            page = self.trino.query('SELECT ' + ','.join(STAGE_FIELDS) + ' FROM iceberg.' + STAGING +
                ' WHERE account_id=' + literal(batch['account_id']) + ' AND batch_id=' + literal(batch['batch_id']) +
                " AND dataset_table<>'publication_receipt' ORDER BY event_id OFFSET " + str(offset) + ' LIMIT 1000')
            actual.extend(page)
            if len(page) < 1000:
                break
            offset += 1000
        signature = lambda e: dumps([e[k] for k in STAGE_FIELDS])
        if Counter(map(signature, actual)) != Counter(map(signature, events)):
            raise RuntimeError('Live staging content differs from the frozen batch')
        for table, columns in SCHEMAS.items():
            partitions = ['assigned_day']
            if table.startswith('gold.'):
                partitions.append('split')
            elif table.endswith('ds_eval_cases_v1'):
                partitions.append('stratum_id')
            elif table.endswith('ds_judge_scores_v1'):
                partitions.append('score_channel')
            target = batch['targets'][table]
            self.ensure_schema(target, columns, partitions, batch, save)
            sql = partition_merge_sql(target, table, columns, batch)
            if sql:
                self.mutate(sql, batch, save)
        verification = self.verify(batch)
        for table, target in batch['targets'].items():
            if target not in batch['registered']:
                r = self.http.post(self.lake_origin + '/api/ui/dataset/register',
                    json={'name': target, 'schema': [[c['name'], c['type']] for c in SCHEMAS[table]]})
                r.raise_for_status()
                result = r.json()
                if result.get('ok') is not True:
                    raise RuntimeError('Live table registration did not succeed')
                batch['registered'].append(target)
                save()
        if 'receipt_event' not in batch:
            batch['receipt_event'] = {'event_id': sha(batch['batch_id'] + ':publication_receipt'),
                'account_id': batch['account_id'], 'batch_id': batch['batch_id'],
                'dataset_table': 'publication_receipt', 'record_key': batch['account_id'],
                'record_payload': dumps({'account_id': batch['account_id'], 'batch_id': batch['batch_id'],
                    'source_hash': batch['source_hash'], 'policy': batch['policy'], 'verified_at': now(),
                    'tables': verification, 'source_records': batch['report']['source_records']})}
            save()
        self.upload([batch['receipt_event']], batch, save)
        receipt = self.trino.query('SELECT ' + ','.join(STAGE_FIELDS) + ' FROM iceberg.' + STAGING +
                                  ' WHERE event_id=' + literal(batch['receipt_event']['event_id']) + ' LIMIT 2')
        if len(receipt) != 1 or signature(receipt[0]) != signature(batch['receipt_event']):
            raise RuntimeError('Publication receipt did not read back exactly')
        return verification

    def verify(self, batch):
        result = {}
        for table, target in batch['targets'].items():
            columns = SCHEMAS[table]
            if schema_columns(self.trino, target) != columns:
                raise RuntimeError('Live table schema differs during readback')
            actual = Counter(canonical_row(row, columns) for row in read_table(self.trino, target, columns))
            expected = Counter(canonical_row(row, columns) for row in batch['rows'][table].values())
            if actual != expected:
                raise RuntimeError('Live table full-field readback differs from the frozen account batch')
            result[target] = {'rows': sum(actual.values()), 'schema_matches': True, 'all_fields_match': True,
                              'content_sha256': sha(dumps(sorted(actual.items())))}
        return result


class LivePublisher:
    def __init__(self, cfg, sink_factory=None, sso=None):
        self.cfg = cfg
        self.registry = AccountRegistry(cfg['accounts_root'])
        self.root = self.registry.root.parent / 'fancyclaw-live'
        self.root.mkdir(mode=0o700, exist_ok=True)
        self.sso = sso or LakeSso(cfg['identity_origin'], [cfg['trino_origin'], cfg['lake_origin']],
                                cfg['username'], cfg['password'])
        self.sink_factory = sink_factory

    def run_once(self):
        self.sso.ensure(self.cfg['trino_origin'])
        self.sso.ensure(self.cfg['lake_origin'])
        trino = TrinoClient(self.cfg['trino_origin'], None, self.cfg['username'], client=self.sso.client)
        sink = self.sink_factory() if self.sink_factory else TrinoLiveSink(trino, self.sso.client, self.cfg['lake_origin'])
        for account in self.registry.list():
            aid = account['account_id']
            path = self.registry.db_path(aid)
            if not path.is_file():
                continue
            self.process_account(aid, path, sink)
            atomic_json(self.root / 'worker-health.json', {'checked_at': now(), 'state': 'running'})

    def process_account(self, aid, path, sink):
        folder = self.root / aid
        folder.mkdir(mode=0o700, exist_ok=True)
        pending, committed, status = (folder / name for name in ('pending.json', 'committed.json', 'status.json'))
        previous = {}
        try:
            previous = private_read(committed) if committed.exists() else {}
            if previous and (previous.get('account_id') != aid or previous.get('targets') != targets_for(aid)):
                raise ValueError('Committed publication belongs to a different account or namespace')
            if pending.exists():
                batch = private_read(pending)
            else:
                records, _ = read_account_records(path, aid, include_external=True)
                batch = build_snapshot(aid, records, previous)
                if previous.get('batch_id') == batch['batch_id']:
                    verified_at = previous['verified_at']
                    if (datetime.now(timezone.utc) - timestamp(verified_at)).total_seconds() >= self.cfg['verify_interval_seconds']:
                        previous['verification'] = sink.verify(previous)
                        previous['verified_at'] = now()
                        atomic_json(committed, previous)
                    atomic_json(status, self.status(previous, 'verified'))
                    return
                atomic_json(pending, batch)
            if batch['account_id'] != aid or batch['targets'] != targets_for(aid):
                raise ValueError('Pending publication belongs to a different account or namespace')
            atomic_json(status, self.status(batch, 'publishing', previous.get('verified_at')))
            save = lambda: atomic_json(pending, batch)
            batch['verification'] = sink.publish(batch, save)
            batch['verified_at'] = now()
            atomic_json(committed, batch)
            atomic_json(status, self.status(batch, 'verified'))
            pending.unlink()
            LOG.info('FancyClaw verified account_id=%s rows=%s', aid,
                     sum(len(rows) for rows in batch['rows'].values()))
        except Exception as error:
            value = self.status(previous or {'account_id': aid, 'targets': targets_for(aid)}, 'retrying')
            value['error_type'] = type(error).__name__
            atomic_json(status, value)
            LOG.warning('FancyClaw account deferred account_id=%s error_type=%s', aid, type(error).__name__)

    @staticmethod
    def status(batch, state, last_verified=None):
        return {'enabled': True, 'account_id': batch['account_id'], 'state': state, 'checked_at': now(),
                'batch_id': batch.get('batch_id'), 'source_records': batch.get('report', {}).get('source_records'),
                'verified_at': batch.get('verified_at') or last_verified, 'targets': batch['targets'],
                'tables': batch.get('verification', {})}

    def close(self):
        self.sso.close()


def install(app, db, auth):
    @app.get('/api/fancyclaw/status', dependencies=auth)
    def status():
        aid = db.account_id
        if not aid or not HEX.fullmatch(aid) or db.path.parent.name != aid or db.path.parent.parent.name != 'users':
            return {'enabled': False, 'state': 'disabled'}
        root = db.path.parent.parent.parent
        if not (root / CONFIG_NAME).is_file():
            return {'account_id': aid, 'enabled': False, 'state': 'disabled'}
        path = root.parent / 'fancyclaw-live' / aid / 'status.json'
        if not path.exists():
            return {'account_id': aid, 'enabled': True, 'state': 'waiting', 'targets': targets_for(aid)}
        value = private_read(path)
        if value.get('account_id') != aid:
            raise ValueError('Account publication status does not match the authenticated account')
        health = root.parent / 'fancyclaw-live' / 'worker-health.json'
        if health.exists():
            worker = private_read(health)
            value['worker_state'] = worker.get('state')
            value['worker_checked_at'] = worker.get('checked_at')
            value['worker_stale'] = (datetime.now(timezone.utc) - timestamp(worker['checked_at'])).total_seconds() > 900
        return value


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--config', type=Path, required=True)
    p.add_argument('--once', action='store_true')
    args = p.parse_args()
    cfg = load_config(args.config)
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    logging.getLogger('httpx').setLevel(logging.WARNING)
    logging.getLogger('httpcore').setLevel(logging.WARNING)
    worker = LivePublisher(cfg)
    with open(worker.root / 'worker.lock', 'a') as lock:
        os.chmod(worker.root / 'worker.lock', 0o600)
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            while True:
                try:
                    worker.run_once()
                except Exception as error:
                    atomic_json(worker.root / 'worker-health.json',
                                {'checked_at': now(), 'state': 'retrying', 'error_type': type(error).__name__})
                    LOG.warning('FancyClaw cycle deferred error_type=%s', type(error).__name__)
                    if args.once:
                        raise
                if args.once:
                    break
                time.sleep(cfg['interval_seconds'])
        finally:
            worker.close()


if __name__ == '__main__':
    main()
