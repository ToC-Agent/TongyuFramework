"""Invoke a catalogued agent, archive its response, and verify lake readback.

This is an agent-invocation record, not an internal model-call trace or a
published FancyClaw training sample. Upload retries reuse the saved checkpoint.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import time
import uuid

import httpx

from diagnostics.fancyclaw_publish import LakeClient, private_json
from tongyu_brain.fancyclaw_export import dumps


from tongyu_brain.agent_platform_client import AgentPlatformClient, origin


def checkpoint(directory, record, prefix, reserved=False):
    if not re.fullmatch(r'tongyu_[a-z][a-z0-9_]{0,40}', prefix):
        raise ValueError('Use a dedicated tongyu_<account> prefix')
    directory = Path(directory)
    if not reserved:
        directory.mkdir(mode=0o700, parents=True, exist_ok=False)
    elif (directory / 'invocation.json').exists() or (directory / 'staging-request.json').exists():
        raise FileExistsError('Invocation checkpoint already exists')
    payload = dumps(record)
    digest = hashlib.sha256(payload.encode()).hexdigest()
    event_id = hashlib.sha256(('agent-platform:' + record['account_id'] + ':' +
                              record['session_id']).encode()).hexdigest()
    event = {'event_id': event_id, 'event_time': record['finished_at'],
             'account_id': record['account_id'], 'agent_id': record['agent_id'],
             'session_id': record['session_id'], 'trace_id': record['trace_id'],
             'record_kind': 'agent_platform.invoke', 'record_payload': payload,
             'payload_sha256': digest, 'training_eligible': False}
    request = {'source': 'tongyu-agent-platform', 'target': 'silver.' + prefix + '_agent_calls_v1',
               'auto_sink': True, 'events': [event]}
    private_json(directory / 'invocation.json', record)
    private_json(directory / 'staging-request.json', request)
    return request


def capture(directory, client, account_id, agent_id, message, prefix):
    if not re.fullmatch(r'tongyu_[a-z][a-z0-9_]{0,40}', prefix):
        raise ValueError('Use a dedicated tongyu_<account> prefix')
    directory = Path(directory)
    # Reserve atomically before an expensive request, including concurrent runs.
    directory.mkdir(mode=0o700, parents=True, exist_ok=False)
    session_id = 'tongyu-bridge-' + uuid.uuid4().hex
    private_json(directory / 'attempt.json', {'account_id': account_id, 'agent_id': agent_id,
                 'session_id': session_id, 'started_at': datetime.now(timezone.utc).isoformat(),
                 'note': 'Do not automatically repeat an invocation with an unknown outcome'})
    record = client.invoke(account_id, agent_id, message, session_id)
    return checkpoint(directory, record, prefix, reserved=True)


def saved_request(directory):
    directory = Path(directory)
    request = json.loads((directory / 'staging-request.json').read_text())
    record = json.loads((directory / 'invocation.json').read_text())
    payload = dumps(record)
    event = request['events'][0]
    if (len(request['events']) != 1 or
            not re.fullmatch(r'silver\.tongyu_[a-z][a-z0-9_]{0,40}_agent_calls_v1', request['target']) or
            not re.fullmatch('[a-f0-9]{64}', event['event_id']) or
            event['event_id'] != hashlib.sha256(('agent-platform:' + record['account_id'] + ':' +
                                               record['session_id']).encode()).hexdigest() or
            request['source'] != 'tongyu-agent-platform' or
            event['record_payload'] != payload or
            event['payload_sha256'] != hashlib.sha256(payload.encode()).hexdigest() or
            any(event[k] != record[k] for k in ('account_id', 'agent_id', 'session_id', 'trace_id'))):
        raise ValueError('Saved invocation and upload checkpoint do not agree')
    return request


def verify(lake, directory, wait_seconds=120):
    directory = Path(directory)
    request = saved_request(directory)
    expected = request['events'][0]
    names = ('event_id', 'account_id', 'session_id', 'agent_id', 'trace_id', 'payload_sha256', 'record_payload')
    sql = ('SELECT ' + ','.join(names) + ' FROM iceberg.' + request['target'] +
           " WHERE event_id='" + expected['event_id'] + "' LIMIT 2")
    query_file = directory / 'readback.sql'
    query_file.write_text(sql + ';\n')
    query_file.chmod(0o600)
    deadline = time.monotonic() + wait_seconds
    error_type = None
    while True:
        try:
            rows = lake.query(sql)
            error_type = None
        except (httpx.HTTPError, RuntimeError) as error:
            if 'SSO session' in str(error):
                raise
            rows, error_type = [], type(error).__name__
        equal = len(rows) == 1 and all(rows[0].get(k) == expected[k] for k in names)
        if rows or time.monotonic() >= deadline:
            break
        time.sleep(min(2, max(0, deadline - time.monotonic())))
    result = {'verified_at': datetime.now(timezone.utc).isoformat(), 'target': request['target'],
              'event_id': expected['event_id'], 'session_id': expected['session_id'],
              'trace_id': expected['trace_id'], 'row_count': len(rows), 'all_fields_match': equal,
              'payload_sha256': expected['payload_sha256'], 'error_type': error_type,
              'scope': 'agent_invocation_in_silver; FancyClaw seven-table publication not implied'}
    private_json(directory / 'readback.json', rows)
    private_json(directory / 'verification.json', result)
    return result


def upload(lake, directory, wait_seconds=120):
    directory = Path(directory)
    request = saved_request(directory)
    receipt = lake.request('POST', '/api/cli/ingest', json=request)
    private_json(directory / 'staging-receipt.json', receipt)
    if receipt.get('invalid', 0):
        raise RuntimeError('Data lake rejected the invocation record')
    return verify(lake, directory, wait_seconds)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--action', choices=('run', 'upload', 'verify'), default='run')
    parser.add_argument('--directory', type=Path, required=True)
    parser.add_argument('--agent-origin')
    parser.add_argument('--published-origin', help='Catalog-advertised origin when accessing through an SSH forward')
    parser.add_argument('--agent-id')
    parser.add_argument('--account-id')
    parser.add_argument('--message')
    parser.add_argument('--prefix')
    parser.add_argument('--lake-origin', default='http://81.70.241.197:31986')
    parser.add_argument('--lake-cookies', type=Path, required=True)
    args = parser.parse_args()
    if args.action == 'run':
        if args.directory.exists():
            parser.error('Directory already exists; use --action upload or verify instead of invoking again')
        if not all((args.agent_origin, args.agent_id, args.account_id, args.message, args.prefix)):
            parser.error('run requires agent-origin, agent-id, account-id, message and prefix')
        if not re.fullmatch(r'tongyu_[a-z][a-z0-9_]{0,40}', args.prefix):
            parser.error('Use a dedicated tongyu_<account> prefix')
        client = AgentPlatformClient(args.agent_origin, os.environ.get('CATALOG_KEY', ''), args.published_origin)
        try:
            capture(args.directory, client, args.account_id, args.agent_id, args.message, args.prefix)
        finally:
            client.client.close()
    lake = LakeClient(origin(args.lake_origin), args.lake_cookies)
    try:
        result = (verify(lake, args.directory) if args.action == 'verify' else upload(lake, args.directory))
        print(dumps(result))
        if not result['all_fields_match']:
            raise SystemExit(1)
    finally:
        lake.client.close()


if __name__ == '__main__':
    main()
