import json
import os
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path


DEFAULT_AGENTS = [
    ('general', 'General Agent', 'Analyze the task and produce a useful answer. Distinguish evidence from assumptions.'),
    ('planner', 'Planning Agent', 'Break a goal into concrete, feasible work and identify dependencies.'),
    ('research', 'Research Agent', 'Analyze supplied evidence, identify gaps, and do not claim to have browsed or verified external sources.'),
    ('coder', 'Coding Agent', 'Produce or review code. Do not claim that code was run or files were modified.'),
    ('office', 'Office Agent', 'Draft structured reports, tables and office content. Do not claim that a local file was generated.'),
    ('reviewer', 'Review Agent', 'Independently review the provided work, identify errors and deliver a corrected result.')
]


def now():
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds')


def uid():
    return uuid.uuid4().hex


def dump(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'))


class Database:
    def __init__(self, path, account_id=None, catalog=None):
        self.path = Path(path)
        self.account_id = account_id
        self.catalog = catalog

    @contextmanager
    def connect(self):
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute('PRAGMA foreign_keys=ON')
        conn.execute('PRAGMA busy_timeout=10000')
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def init(self):
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(self.path, os.O_CREAT | os.O_RDWR, 0o600)
        os.close(fd)
        self.path.chmod(0o600)
        with self.connect() as conn:
            conn.execute('PRAGMA journal_mode=WAL')
            conn.executescript('''
            CREATE TABLE IF NOT EXISTS sessions (
                id TEXT PRIMARY KEY, title TEXT NOT NULL, created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS turns (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
                request_id TEXT UNIQUE NOT NULL, user_text TEXT NOT NULL,
                assistant_text TEXT NOT NULL, created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS ix_turns_session ON turns(session_id,id);
            CREATE TABLE IF NOT EXISTS traces (
                id INTEGER PRIMARY KEY AUTOINCREMENT, timestamp TEXT NOT NULL,
                kind TEXT NOT NULL, status TEXT, session_id TEXT, request_id TEXT,
                task_id TEXT, agent_id TEXT, details TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS ix_traces_session ON traces(session_id,id);
            CREATE INDEX IF NOT EXISTS ix_traces_task ON traces(task_id,id);
            CREATE INDEX IF NOT EXISTS ix_traces_request ON traces(request_id,id);
            CREATE TABLE IF NOT EXISTS agents (
                id TEXT PRIMARY KEY, name TEXT NOT NULL, prompt TEXT NOT NULL,
                enabled INTEGER NOT NULL, updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS tasks (
                id TEXT PRIMARY KEY, instruction TEXT NOT NULL, status TEXT NOT NULL,
                plan TEXT, result TEXT, error TEXT, created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS steps (
                task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
                id TEXT NOT NULL, agent_id TEXT NOT NULL, instruction TEXT NOT NULL,
                deps TEXT NOT NULL, status TEXT NOT NULL, result TEXT, error TEXT,
                PRIMARY KEY(task_id,id)
            );
            CREATE TABLE IF NOT EXISTS devices (
                id TEXT PRIMARY KEY, name TEXT NOT NULL, token_hash TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            ''')
            if self.catalog is None:
                conn.executemany('INSERT OR IGNORE INTO agents VALUES(?,?,?,?,?)',
                    [(i, name, prompt, 1, now()) for i, name, prompt in DEFAULT_AGENTS])
            else:
                # Migration: identical old seeds become public references; custom edits
                # remain private under a new ID. Existing task/trace history is immutable.
                from .catalog import reserved
                originals = {i:(name,prompt) for i,name,prompt in DEFAULT_AGENTS}
                old_rows = list(conn.execute('SELECT * FROM agents'))
                for row in old_rows:
                    aid=row['id']
                    if not reserved(aid): continue
                    unchanged = aid in originals and (row['name'],row['prompt'])==originals[aid] and row['enabled']==1
                    if not unchanged:
                        replacement='legacy-'+uid()
                        conn.execute('UPDATE agents SET id=? WHERE id=?',(replacement,aid))
                        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='schedules'").fetchone():
                            conn.execute("UPDATE schedules SET employee_id=? WHERE employee_id=? AND status='scheduled'",(replacement,aid))
                        self.record('agent.migrated','ok',agent_id=replacement,details={'old_id':aid},conn=conn)
                    else:
                        conn.execute('DELETE FROM agents WHERE id=?',(aid,))
            conn.execute("UPDATE tasks SET status='interrupted', error='Service restarted', updated_at=? WHERE status IN ('queued','planning','running')", (now(),))
            conn.execute("UPDATE steps SET status='interrupted' WHERE status IN ('queued','running') AND task_id IN (SELECT id FROM tasks WHERE status='interrupted')")

    def record(self, kind, status=None, session_id=None, request_id=None,
               task_id=None, agent_id=None, details=None, conn=None):
        row = (now(), kind, status, session_id, request_id, task_id, agent_id, dump(details or {}))
        sql = 'INSERT INTO traces(timestamp,kind,status,session_id,request_id,task_id,agent_id,details) VALUES(?,?,?,?,?,?,?,?)'
        if conn is not None:
            return conn.execute(sql, row).lastrowid
        with self.connect() as c:
            return c.execute(sql, row).lastrowid

    def create_session(self, title='New conversation'):
        sid = uid()
        t = now()
        with self.connect() as c:
            c.execute('INSERT INTO sessions VALUES(?,?,?,?)', (sid, title, t, t))
            self.record('session.created', 'ok', session_id=sid, conn=c)
        return sid

    def session(self, sid):
        with self.connect() as c:
            row = c.execute('SELECT * FROM sessions WHERE id=?', (sid,)).fetchone()
        if row is None:
            raise KeyError(sid)
        return dict(row)

    def list_sessions(self, limit=100):
        with self.connect() as c:
            return [dict(r) for r in c.execute('SELECT s.*, (SELECT COUNT(*) FROM turns t WHERE t.session_id=s.id) AS turns FROM sessions s ORDER BY updated_at DESC LIMIT ?', (limit,))]

    def history(self, sid, limit=12):
        with self.connect() as c:
            rows = list(c.execute('SELECT user_text,assistant_text FROM turns WHERE session_id=? ORDER BY id DESC LIMIT ?', (sid, limit)))
        messages = []
        for row in reversed(rows):
            messages.extend([{'role': 'user', 'content': row['user_text']}, {'role': 'assistant', 'content': row['assistant_text']}])
        return messages

    def session_detail(self, sid, limit=1000):
        with self.connect() as c:
            row = c.execute('SELECT * FROM sessions WHERE id=?', (sid,)).fetchone()
            if row is None:
                raise KeyError(sid)
            count = c.execute('SELECT COUNT(*) FROM turns WHERE session_id=?', (sid,)).fetchone()[0]
            turns = list(c.execute('SELECT user_text,assistant_text FROM turns WHERE session_id=? ORDER BY id DESC LIMIT ?', (sid, limit)))
        messages = []
        for turn in reversed(turns):
            messages.extend([{'role': 'user', 'content': turn['user_text']}, {'role': 'assistant', 'content': turn['assistant_text']}])
        return {**dict(row), 'session_id': sid, 'turns': count, 'messages': messages, 'truncated': count > limit}

    def save_turn(self, sid, rid, message, answer, details):
        with self.connect() as c:
            c.execute('INSERT INTO turns(session_id,request_id,user_text,assistant_text,created_at) VALUES(?,?,?,?,?)', (sid, rid, message, answer, now()))
            c.execute('UPDATE sessions SET updated_at=? WHERE id=?', (now(), sid))
            self.record('chat.completed', 'ok', session_id=sid, request_id=rid, details=details, conn=c)

    def delete_session(self, sid):
        with self.connect() as c:
            if c.execute('DELETE FROM sessions WHERE id=?', (sid,)).rowcount != 1:
                raise KeyError(sid)
            c.execute('DELETE FROM traces WHERE session_id=?', (sid,))
            for table in ('interaction_inputs','interaction_outputs'):
                if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(table,)).fetchone():
                    c.execute(f'DELETE FROM {table} WHERE session_id=?',(sid,))

    def traces(self, after_id=0, limit=100, **filters):
        where = ['id > ?']
        values = [after_id]
        for key in ('kind', 'session_id', 'request_id', 'task_id', 'agent_id'):
            if filters.get(key) is not None:
                where.append(f'{key} = ?')
                values.append(filters[key])
        values.append(limit)
        with self.connect() as c:
            rows = c.execute('SELECT * FROM traces WHERE ' + ' AND '.join(where) + ' ORDER BY id LIMIT ?', values)
            return [{**dict(r), 'account_id': self.account_id, 'details': json.loads(r['details'])} for r in rows]

    def agents(self, enabled_only=False):
        sql = 'SELECT * FROM agents' + (' WHERE enabled=1' if enabled_only else '') + ' ORDER BY id'
        with self.connect() as c:
            private = [{**dict(r), 'enabled': bool(r['enabled']), 'scope':'private'} for r in c.execute(sql)]
        return (self.catalog.agents(enabled_only) if self.catalog else []) + private

    def put_agent(self, aid, name, prompt, enabled):
        if self.catalog:
            from .catalog import reserved
            if reserved(aid): raise ValueError('Public expert is read-only')
        with self.connect() as c:
            c.execute('INSERT INTO agents VALUES(?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET name=excluded.name,prompt=excluded.prompt,enabled=excluded.enabled,updated_at=excluded.updated_at', (aid, name, prompt, int(enabled), now()))
            self.record('agent.configured', 'ok', agent_id=aid, details={'enabled': enabled}, conn=c)

    def create_task(self, instruction):
        tid = uid()
        t = now()
        with self.connect() as c:
            c.execute('INSERT INTO tasks VALUES(?,?,?,?,?,?,?,?)', (tid, instruction, 'queued', None, None, None, t, t))
            self.record('task.created', 'queued', task_id=tid, conn=c)
        return tid

    def task_state(self, tid, status, result=None, error=None):
        with self.connect() as c:
            c.execute('UPDATE tasks SET status=?,result=?,error=?,updated_at=? WHERE id=?', (status, result, error, now(), tid))
            if status in ('failed', 'cancelled', 'interrupted'):
                c.execute("UPDATE steps SET status=? WHERE task_id=? AND status IN ('queued','running')", (status, tid))
            self.record('task.' + status, status, task_id=tid, details={'error_type': error} if error else {}, conn=c)

    def save_plan(self, tid, plan):
        with self.connect() as c:
            c.execute('UPDATE tasks SET plan=?, updated_at=? WHERE id=?', (dump(plan), now(), tid))
            c.executemany('INSERT INTO steps(task_id,id,agent_id,instruction,deps,status) VALUES(?,?,?,?,?,?)',
                [(tid, s['id'], s['agent_id'], s['instruction'], dump(s['depends_on']), 'queued') for s in plan['steps']])
            self.record('task.plan_created', 'ok', task_id=tid, details={'steps': len(plan['steps'])}, conn=c)

    def step_state(self, tid, sid, aid, status, result=None, error=None, details=None):
        with self.connect() as c:
            c.execute('UPDATE steps SET status=?,result=?,error=? WHERE task_id=? AND id=?', (status,result,error,tid,sid))
            self.record('agent.' + status, status, task_id=tid, agent_id=aid,
                details={'step_id': sid, **(details or {})}, conn=c)

    def task(self, tid):
        with self.connect() as c:
            row = c.execute('SELECT * FROM tasks WHERE id=?', (tid,)).fetchone()
            if row is None:
                raise KeyError(tid)
            steps = [{**dict(r), 'depends_on': json.loads(r['deps'])} for r in c.execute('SELECT * FROM steps WHERE task_id=? ORDER BY rowid', (tid,))]
        result = dict(row)
        result['plan'] = json.loads(row['plan']) if row['plan'] else None
        for s in steps:
            s.pop('deps')
        return {**result, 'task_id': tid, 'steps': steps}

    def delete_task(self, tid):
        with self.connect() as c:
            if c.execute('DELETE FROM tasks WHERE id=?', (tid,)).rowcount != 1:
                raise KeyError(tid)
            c.execute('DELETE FROM traces WHERE task_id=?', (tid,))

    def list_tasks(self, limit):
        with self.connect() as c:
            return [dict(r) for r in c.execute('SELECT id,status,created_at,updated_at FROM tasks ORDER BY created_at DESC LIMIT ?', (limit,))]

    def create_device(self, name, token_hash):
        did = uid()
        with self.connect() as c:
            c.execute('INSERT INTO devices VALUES(?,?,?,?)', (did, name, token_hash, now()))
            self.record('device.registered', 'ok', details={'device_id': did}, conn=c)
        return did

    def device(self, did):
        with self.connect() as c:
            row = c.execute('SELECT * FROM devices WHERE id=?', (did,)).fetchone()
        if row is None:
            raise KeyError(did)
        return dict(row)

    def list_devices(self):
        with self.connect() as c:
            return [dict(r) for r in c.execute('SELECT id,name,created_at FROM devices ORDER BY created_at')]

    def delete_device(self, did):
        with self.connect() as c:
            if c.execute('DELETE FROM devices WHERE id=?', (did,)).rowcount != 1:
                raise KeyError(did)
            self.record('device.revoked', 'ok', details={'device_id': did}, conn=c)
