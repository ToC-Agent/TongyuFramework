"""Account-scoped external calls with durable invocation and delivery queues."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime, timezone
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import sqlite3
import time
import threading
import uuid

from fastapi import HTTPException, Query
from fastapi.responses import HTMLResponse
import httpx
from pydantic import BaseModel, ConfigDict, Field

from .agent_platform_client import AgentPlatformClient, origin
from .redaction import redact

LOG = logging.getLogger('uvicorn.error')
CONFIG_NAME = 'external-agent-platform.json'
SOURCE = 'tongyu-agent-platform'
HEX = re.compile('[a-f0-9]{32}')


def dump(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def now():
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds')


def load_config(root):
    if root is None:
        return None
    path = Path(root) / CONFIG_NAME
    if not path.exists():
        return None
    if path.is_symlink() or os.name == 'posix' and path.stat().st_mode & 0o077:
        raise ValueError('External-agent configuration must be a private regular file')
    value = json.loads(path.read_text())
    keys = {'enabled', 'agent_origin', 'catalog_key', 'lake_origin', 'lake_agent_token', 'lake_query_key', 'accounts'}
    if set(value) not in (keys, keys | {'default_account_policy'}) or type(value['enabled']) is not bool:
        raise ValueError('Invalid external-agent configuration')
    value['agent_origin'] = origin(value['agent_origin'])
    value['lake_origin'] = origin(value['lake_origin'])
    for key in ('catalog_key', 'lake_agent_token', 'lake_query_key'):
        if not isinstance(value[key], str) or not value[key].strip():
            raise ValueError('Missing service credential')
    if not re.fullmatch(r'agt_[A-Za-z0-9_-]{8,512}', value['lake_agent_token']):
        raise ValueError('A scoped lake agent token is required')
    if not re.fullmatch(r'(?:dlk_|fk_)[A-Za-z0-9_-]{8,512}', value['lake_query_key']):
        raise ValueError('A read-only lake query key is required')
    accounts = value['accounts']
    if not isinstance(accounts, dict):
        raise ValueError('Account policies must be a mapping')
    for aid, policy in accounts.items():
        if not isinstance(aid, str) or not HEX.fullmatch(aid):
            raise ValueError('Invalid account policy')
    policies = list(accounts.values())
    if 'default_account_policy' in value:
        policies.append(value['default_account_policy'])
    if not policies:
        raise ValueError('Select accounts or configure the policy for all accounts')
    for policy in policies:
        if not isinstance(policy, dict) or set(policy) != {'prefix', 'agents'}:
            raise ValueError('Invalid account policy')
        if not re.fullmatch(r'tongyu_[a-z][a-z0-9_]{0,40}', policy['prefix']):
            raise ValueError('An account-specific target prefix is required')
        if not isinstance(policy['agents'], list) or not policy['agents']:
            raise ValueError('Explicitly select published agent deployments')
        policy['agents'] = [str(uuid.UUID(a)) for a in policy['agents']]
    return value


def policy_for(cfg, aid):
    if not isinstance(aid, str) or not HEX.fullmatch(aid):
        return None
    return cfg['accounts'].get(aid, cfg.get('default_account_policy'))


def account_coverage(registry, cfg=None):
    """Operator-only inventory; callers authenticate through AccountRouter."""
    cfg = load_config(registry.root) if cfg is None else cfg
    result = []
    for account in registry.list():
        aid = account['account_id']
        policy = policy_for(cfg, aid) if cfg and cfg['enabled'] else None
        result.append({'account_id': aid, 'username': account['username'],
                       'enabled': policy is not None,
                       'target': 'silver.' + policy['prefix'] + '_agent_calls_v1' if policy else None,
                       'agents': policy['agents'] if policy else []})
    return result


def account_config(root, aid):
    cfg = load_config(root)
    return cfg if cfg and cfg['enabled'] and policy_for(cfg, aid) else None


class CallStore:
    def __init__(self, path, account_id):
        self.path, self.account_id = Path(path), account_id
        with self.connect() as c:
            c.executescript('''
            CREATE TABLE IF NOT EXISTS external_agent_calls (
                request_id TEXT PRIMARY KEY, agent_id TEXT NOT NULL, session_id TEXT NOT NULL,
                message TEXT NOT NULL, input_sha256 TEXT NOT NULL,
                invocation_state TEXT NOT NULL, delivery_state TEXT NOT NULL,
                record_payload TEXT, event_payload TEXT, event_id TEXT,
                attempts INTEGER NOT NULL DEFAULT 0, next_attempt REAL NOT NULL DEFAULT 0,
                last_error_type TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL, verified_at TEXT
            );
            CREATE INDEX IF NOT EXISTS ix_external_agent_delivery
              ON external_agent_calls(delivery_state,next_attempt);
            ''')

    @contextmanager
    def connect(self):
        c = sqlite3.connect(self.path, timeout=10)
        c.row_factory = sqlite3.Row
        try:
            with c:
                yield c
        finally:
            c.close()

    def get(self, rid):
        with self.connect() as c:
            row = c.execute('SELECT * FROM external_agent_calls WHERE request_id=?', (rid,)).fetchone()
        return dict(row) if row else None

    def enqueue(self, rid, agent_id, message):
        fingerprint = hashlib.sha256(dump([agent_id, message]).encode()).hexdigest()
        sid = 'tongyu-bridge-' + hashlib.sha256((self.account_id + ':' + rid).encode()).hexdigest()[:32]
        with self.connect() as c:
            c.execute('BEGIN IMMEDIATE')
            old = c.execute('SELECT * FROM external_agent_calls WHERE request_id=?', (rid,)).fetchone()
            if old:
                if old['input_sha256'] != fingerprint:
                    raise ValueError('The request ID already belongs to different input')
                return dict(old)
            pending = c.execute("SELECT count(*) FROM external_agent_calls WHERE delivery_state!='verified'").fetchone()[0]
            if pending >= 500:
                raise OverflowError('The delivery queue is full')
            c.execute('''INSERT INTO external_agent_calls
              (request_id,agent_id,session_id,message,input_sha256,invocation_state,delivery_state,created_at,updated_at)
              VALUES(?,?,?,?,?,'queued','waiting',?,?)''', (rid, agent_id, sid, message, fingerprint, now(), now()))
        return self.get(rid)

    def recover_invoking(self):
        # Run once after the single-worker service starts. Unknown model outcomes
        # are archived, never put back into the model invocation queue.
        with self.connect() as c:
            rows = [dict(r) for r in c.execute("SELECT * FROM external_agent_calls WHERE invocation_state='invoking'")]
        for row in rows:
            self.complete(row, failure_record(self.account_id, row, 'unknown', 'ServiceRestart'), 'unknown')

    def claim(self):
        with self.connect() as c:
            c.execute('BEGIN IMMEDIATE')
            row = c.execute("SELECT * FROM external_agent_calls WHERE invocation_state='queued' ORDER BY created_at LIMIT 1").fetchone()
            if not row:
                return None
            started = now()
            c.execute("UPDATE external_agent_calls SET invocation_state='invoking',updated_at=? WHERE request_id=?",
                      (started, row['request_id']))
        result = dict(row)
        result['updated_at'] = started
        return result

    def complete(self, row, record, state):
        payload = dump(record)
        event_id = hashlib.sha256(('agent-platform:' + self.account_id + ':' + row['session_id']).encode()).hexdigest()
        event = {'event_id': event_id, 'event_time': record['finished_at'], 'account_id': self.account_id,
                 'agent_id': row['agent_id'], 'session_id': row['session_id'], 'trace_id': record['trace_id'],
                 'record_kind': 'agent_platform.invoke', 'record_payload': payload,
                 'payload_sha256': hashlib.sha256(payload.encode()).hexdigest(), 'training_eligible': False}
        with self.connect() as c:
            c.execute('''UPDATE external_agent_calls SET invocation_state=?,delivery_state='pending',
              record_payload=?,event_payload=?,event_id=?,updated_at=?,next_attempt=0,last_error_type=?
              WHERE request_id=? AND record_payload IS NULL''',
                      (state, payload, dump(event), event_id, now(), record.get('error_type', ''), row['request_id']))

    def ready_deliveries(self):
        with self.connect() as c:
            return [dict(r) for r in c.execute("SELECT * FROM external_agent_calls WHERE delivery_state IN ('pending','accepted') AND next_attempt<=? ORDER BY created_at LIMIT 10", (time.time(),))]

    def delivery(self, rid, state, error='', verified=False):
        with self.connect() as c:
            row = c.execute('SELECT attempts FROM external_agent_calls WHERE request_id=?', (rid,)).fetchone()
            attempts = row['attempts'] + int(bool(error))
            delay = min(300, 2 ** min(attempts, 8)) if error else 0
            c.execute('''UPDATE external_agent_calls SET delivery_state=?,attempts=?,next_attempt=?,
              last_error_type=?,updated_at=?,verified_at=COALESCE(?,verified_at) WHERE request_id=?''',
                      (state, attempts, time.time() + delay, error, now(), now() if verified else None, rid))

    def recent(self, limit):
        with self.connect() as c:
            return [dict(r) for r in c.execute('SELECT * FROM external_agent_calls ORDER BY created_at DESC LIMIT ?', (limit,))]


def failure_record(aid, row, state, error_type):
    return redact({'schema_version': 'agent-platform-invocation-v1', 'account_id': aid, 'agent_id': row['agent_id'],
            'session_id': row['session_id'], 'trace_id': 'agent-platform:' + row['agent_id'] + ':' + row['session_id'],
            'started_at': row['updated_at'], 'finished_at': now(), 'success': False if state == 'failed' else None,
            'request': {'session_id': row['session_id'], 'input': {'message': row['message'], 'data': {}}},
            'response': None, 'error_type': error_type, 'outcome': state, 'model_usage': None, 'cost': None,
            'event_granularity': 'agent_invocation', 'purpose': 'operational_usage', 'training_eligible': False})


class LakeTransport:
    def __init__(self, cfg, client=None):
        self.cfg = cfg
        self.client = client or httpx.Client(timeout=httpx.Timeout(90, connect=8), trust_env=False, follow_redirects=False)

    def request(self, path, body, headers):
        response = self.client.post(self.cfg['lake_origin'] + path, json=body, headers=headers)
        response.raise_for_status()
        result = response.json()
        if result.get('ok') is False or result.get('error'):
            raise RuntimeError('Lake rejected the request')
        return result

    def ingest(self, target, event):
        result = self.request('/openapi/v1/ingest/events',
                              {'source': SOURCE, 'target': target, 'events': [event], 'auto_sink': True},
                              {'X-API-Key': 'agent', 'X-Agent-Token': self.cfg['lake_agent_token']})
        if (result.get('invalid', 0) or result.get('accepted') != 1 or
                result.get('inserted', 0) + result.get('duplicates', 0) != 1):
            raise RuntimeError('Lake ingest receipt did not accept the saved event')

    def readback(self, target, event):
        fields = ('event_id', 'account_id', 'agent_id', 'session_id', 'trace_id', 'payload_sha256', 'record_payload')
        sql = ('SELECT ' + ','.join(fields) + ' FROM iceberg.' + target +
               " WHERE event_id='" + event['event_id'] + "' AND account_id='" + event['account_id'] + "' LIMIT 2")
        result = self.request('/openapi/v1/dataset/query', {'sql': sql}, {'X-API-Key': self.cfg['lake_query_key']})
        rows = [dict(zip(result['columns'], row)) if isinstance(row, list) else row for row in result['rows']]
        if not rows:
            return 'waiting'
        if len(rows) != 1 or any(rows[0].get(k) != event[k] for k in fields):
            return 'mismatch'
        return 'verified'

    def close(self):
        self.client.close()


class ExternalAgentEngine:
    def __init__(self, registry, agent_factory=None, lake_factory=None):
        self.registry = registry
        self.agent_factory = agent_factory or (lambda cfg: AgentPlatformClient(cfg['agent_origin'], cfg['catalog_key']))
        self.lake_factory = lake_factory or LakeTransport
        self.recovered = set()
        self.ingest_lock = threading.Lock()

    def run_once(self):
        cfg = load_config(self.registry.root)
        if not cfg or not cfg['enabled']:
            return
        accounts = [(a['account_id'], policy_for(cfg, a['account_id'])) for a in self.registry.list()]
        accounts = [(aid, policy) for aid, policy in accounts if policy]
        if not accounts:
            return
        # One slow account must not prevent the other accounts from being called.
        with ThreadPoolExecutor(max_workers=min(4, len(accounts))) as pool:
            futures = [pool.submit(self.process_account, cfg, aid, policy) for aid, policy in accounts]
            for future in futures:
                future.result()

    def process_account(self, cfg, aid, policy):
        try:
            path = self.registry.db_path(aid)
            if not self.registry.get(aid) or not path.is_file():
                return
            store = CallStore(path, aid)
            if aid not in self.recovered:
                store.recover_invoking()
                self.recovered.add(aid)
            row = store.claim()
            if row:
                agent = None
                try:
                    agent = self.agent_factory(cfg)
                    if row['agent_id'] not in policy['agents']:
                        raise ValueError('Deployment is no longer enabled')
                    record = agent.invoke(aid, row['agent_id'], row['message'], row['session_id'], purpose='operational_usage')
                    store.complete(row, record, 'succeeded')
                except Exception as error:
                    state = 'failed' if isinstance(error, (ValueError, httpx.HTTPStatusError)) else 'unknown'
                    store.complete(row, failure_record(aid, row, state, type(error).__name__), state)
                    LOG.warning('external agent call stored: outcome=%s error_type=%s', state, type(error).__name__)
                finally:
                    if agent is not None:
                        agent.close()
            lake = self.lake_factory(cfg)
            try:
                target = 'silver.' + policy['prefix'] + '_agent_calls_v1'
                for pending in store.ready_deliveries():
                    state = pending['delivery_state']
                    try:
                        event = json.loads(pending['event_payload'])
                        if state == 'pending':
                            # Shared default targets use a single sink request at
                            # a time; retries still reuse the frozen event ID.
                            with self.ingest_lock:
                                lake.ingest(target, event)
                            store.delivery(pending['request_id'], 'accepted')
                            state = 'accepted'
                        check = lake.readback(target, event)
                        if check == 'verified':
                            store.delivery(pending['request_id'], 'verified', verified=True)
                        elif check == 'mismatch':
                            store.delivery(pending['request_id'], 'blocked', 'ReadbackMismatch')
                        else:
                            store.delivery(pending['request_id'], 'accepted', 'ReadbackWaiting')
                    except Exception as error:
                        store.delivery(pending['request_id'], state, type(error).__name__)
            finally:
                lake.close()
        except Exception as error:
            LOG.warning('external agent account deferred: account_id=%s error_type=%s', aid, type(error).__name__)

    async def run(self):
        while True:
            try:
                await asyncio.to_thread(self.run_once)
            except Exception as error:
                LOG.warning('external agent queue deferred: error_type=%s', type(error).__name__)
            await asyncio.sleep(2)


class InvokeRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    request_id: str = Field(pattern=r'^[a-f0-9]{32}$')
    agent_id: str = Field(min_length=36, max_length=36)
    message: str = Field(min_length=1, max_length=20000)


def public_call(row):
    fields = ('request_id', 'agent_id', 'session_id', 'invocation_state', 'delivery_state',
              'event_id', 'created_at', 'updated_at', 'verified_at', 'last_error_type')
    result = {key: row[key] for key in fields}
    result['message'] = row['message']
    result['record'] = json.loads(row['record_payload']) if row['record_payload'] else None
    return result


def install(app, db, auth):
    def context():
        root = db.path.parent.parent.parent if (db.account_id and db.path.parent.name == db.account_id and
                                                db.path.parent.parent.name == 'users') else None
        try:
            cfg = account_config(root, db.account_id)
        except (ValueError, OSError):
            raise HTTPException(503, 'External agent configuration unavailable') from None
        if not cfg:
            raise HTTPException(403, 'External agents are not enabled for this account')
        return cfg, CallStore(db.path, db.account_id)

    @app.get('/api/agent-platform/agents', dependencies=auth)
    async def agents():
        cfg, _ = context()
        client = AgentPlatformClient(cfg['agent_origin'], cfg['catalog_key'])
        try:
            items = await asyncio.to_thread(client.agents, policy_for(cfg, db.account_id)['agents'])
            return {'items': items}
        except (httpx.HTTPError, ValueError, KeyError):
            raise HTTPException(503, 'Agent catalog temporarily unavailable') from None
        finally:
            client.close()

    @app.post('/api/agent-platform/calls', dependencies=auth, status_code=202)
    def create_call(request: InvokeRequest):
        cfg, store = context()
        try:
            aid = str(uuid.UUID(request.agent_id))
        except ValueError:
            raise HTTPException(422, 'Invalid agent deployment ID') from None
        if aid not in policy_for(cfg, db.account_id)['agents']:
            raise HTTPException(403, 'This deployment is not enabled')
        if not request.message.strip():
            raise HTTPException(422, 'A nonempty message is required')
        try:
            return public_call(store.enqueue(request.request_id, aid, request.message))
        except ValueError:
            raise HTTPException(409, 'Request ID already belongs to different input') from None
        except OverflowError:
            raise HTTPException(503, 'Archive queue is full; try again later') from None

    @app.get('/api/agent-platform/calls', dependencies=auth)
    def calls(limit: int = Query(20, ge=1, le=100)):
        _, store = context()
        return {'items': [public_call(row) for row in store.recent(limit)]}

    @app.get('/api/agent-platform/status', dependencies=auth)
    def status():
        cfg, _ = context()
        policy = policy_for(cfg, db.account_id)
        return {'account_id': db.account_id, 'enabled': True,
                'target': 'silver.' + policy['prefix'] + '_agent_calls_v1',
                'agents': policy['agents']}

    @app.get('/api/agent-platform/calls/{request_id}', dependencies=auth)
    def call(request_id: str):
        _, store = context()
        row = store.get(request_id)
        if not row:
            raise HTTPException(404, 'Call not found')
        return public_call(row)


def install_gateway(app, registry):
    previous = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(application):
        async with previous(application):
            engine = ExternalAgentEngine(registry)
            application.state.external_agent_engine = engine
            task = asyncio.create_task(engine.run(), name='tongyu-external-agent-sync')
            try:
                yield
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    app.router.lifespan_context = lifespan

    @app.get('/agent-platform', response_class=HTMLResponse, include_in_schema=False)
    def page():
        return HTMLResponse(Path(__file__).with_name('agent_platform.html').read_text(),
                            headers={'Cache-Control': 'no-store', 'X-Frame-Options': 'DENY',
                                     'Referrer-Policy': 'no-referrer'})
