"""Freeze read-only, redacted snapshots of all registered Tongyu accounts."""
import argparse
from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3

from tongyu_brain.accounts import AccountRegistry
from tongyu_brain.redaction import redact


QUERIES = {
    'interaction_input': ('interaction_inputs', 'SELECT request_id,session_id,message,created_at FROM interaction_inputs ORDER BY rowid'),
    'interaction_turn': ('turns', 'SELECT request_id,session_id,user_text,assistant_text,created_at FROM turns ORDER BY id'),
    'interaction_output': ('interaction_outputs', 'SELECT request_id,session_id,answer,finish_reason,created_at FROM interaction_outputs ORDER BY rowid'),
    'task': ('tasks', 'SELECT id,instruction,status,plan,result,error,created_at,updated_at FROM tasks ORDER BY created_at'),
    'employee_step': ('steps', 'SELECT task_id,id,agent_id,instruction,deps,status,result,error FROM steps ORDER BY task_id,rowid'),
    'trace': ('traces', 'SELECT id,timestamp,kind,status,session_id,request_id,task_id,agent_id,details FROM traces ORDER BY id'),
}


def read_account_records(source, account_id, include_external=False):
    """Read one consistent account snapshot without initializing its database."""
    records, absent = [], []
    with closing(sqlite3.connect(Path(source).resolve().as_uri() + '?mode=ro', uri=True)) as c:
        c.row_factory = sqlite3.Row
        c.execute('PRAGMA query_only=ON')
        c.execute('BEGIN')
        tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        # Newer Brain releases classify workspace/connector tasks as private.
        # Respect that classification in the independent normative publisher too.
        private_tasks, private_sessions, private_requests = set(), set(), set()
        if 'tasks' in tables:
            private_tasks.update(r[0] for r in c.execute(
                "SELECT id FROM tasks WHERE instruction LIKE '[PRIVATE_WORKSPACE]%'"))
        if 'traces' in tables:
            for row in c.execute('SELECT task_id,session_id,request_id,kind,details FROM traces'):
                details = json.loads(row['details'])
                if not isinstance(details, dict):
                    details = {}
                scoped_tool = row['kind'] == 'harness.started' or row['kind'].startswith(('harness.tool.', 'tool.'))
                if row['task_id'] and (scoped_tool or details.get('library_query') or details.get('lake_plain') is False):
                    private_tasks.add(row['task_id'])
                if row['kind'] == 'chat.started' and details.get('lake_plain') is False:
                    if row['session_id']:
                        private_sessions.add(row['session_id'])
                    if row['request_id']:
                        private_requests.add(row['request_id'])
        for kind, (table, sql) in QUERIES.items():
            if table not in tables:
                absent.append(table)
                continue
            for row in c.execute(sql):
                item = dict(row)
                if ((item.get('id') if kind == 'task' else item.get('task_id')) in private_tasks or
                        item.get('session_id') in private_sessions or item.get('request_id') in private_requests):
                    continue
                for key in ('plan', 'deps', 'details'):
                    if item.get(key) is not None:
                        item[key] = json.loads(item[key])
                records.append(redact({'schema_version': 1, 'account_id': account_id,
                                       'record_type': kind, 'data': item}))
        if include_external and 'external_agent_calls' in tables:
            for row in c.execute('SELECT request_id,created_at,record_payload FROM external_agent_calls '
                                 'WHERE record_payload IS NOT NULL ORDER BY created_at,request_id'):
                invocation = json.loads(row['record_payload'])
                if invocation.get('account_id') != account_id:
                    raise ValueError('External invocation belongs to a different account')
                records.append(redact({'schema_version': 1, 'account_id': account_id,
                    'record_type': 'agent_invocation', 'data': {'request_id': row['request_id'],
                    'created_at': row['created_at'], 'invocation': invocation}}))
    return records, absent


def export_accounts(accounts_root, output):
    registry = AccountRegistry(accounts_root)
    # Read the registry without creating it or invoking startup migrations.
    with closing(sqlite3.connect(registry.path.as_uri() + '?mode=ro', uri=True)) as c:
        c.row_factory = sqlite3.Row
        accounts = [dict(r) for r in c.execute(
            'SELECT id AS account_id,username,created_at FROM accounts ORDER BY username')]
    output = Path(output)
    output.mkdir(parents=True, mode=0o700, exist_ok=False)
    manifest = {'schema_version': 1, 'redacted_before_export': True, 'accounts': []}
    for account in accounts:
        aid = account['account_id']
        source = registry.db_path(aid)
        entry = {**account, 'snapshot_started_at': datetime.now(timezone.utc).isoformat(),
                 'source_exists': source.is_file(), 'record_types': {}, 'absent_tables': []}
        if source.is_file():
            path = output / (aid + '.jsonl')
            digest, counts = hashlib.sha256(), Counter()
            records, entry['absent_tables'] = read_account_records(source, aid)
            with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), 'wb') as f:
                for record in records:
                    raw = (json.dumps(record, ensure_ascii=False, separators=(',', ':'), allow_nan=False) + '\n').encode()
                    f.write(raw)
                    digest.update(raw)
                    counts[record['record_type']] += 1
            entry.update(file=path.name, sha256=digest.hexdigest(), bytes=path.stat().st_size,
                         records=sum(counts.values()), record_types=dict(counts))
        entry['snapshot_finished_at'] = datetime.now(timezone.utc).isoformat()
        manifest['accounts'].append(entry)
    path = output / 'accounts-manifest.json'
    with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), 'w') as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2)
        f.write('\n')
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--accounts-root', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(export_accounts(args.accounts_root, args.output), ensure_ascii=False))


if __name__ == '__main__':
    main()
