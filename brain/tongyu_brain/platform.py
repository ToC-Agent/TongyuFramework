"""B owns: direct account registration, account-scoped data & library.
Existing AccountRouter supplies trusted tenant context, never accept account_id from UI.
"""
import asyncio
import sqlite3
from datetime import datetime
from typing import Literal
from fastapi import HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from .db import now, uid, dump
from .redaction import redact
from .personal_export import export_response
from .personal_library import init_library, install_library, store_document, search_library
from .personal_settings import init_settings, install_settings


class RegisterRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    username: str = Field(min_length=3, max_length=48, pattern=r'^[a-zA-Z0-9_.-]+$')
    password: SecretStr = Field(min_length=12, max_length=128)


def install_auth(app, registry, limiter):
    @app.post('/api/auth/register', status_code=201)
    async def register(request: RegisterRequest):
        if not limiter.allow(request.username.lower()):
            raise HTTPException(429, 'Too many attempts', headers={'Retry-After': '60', 'Cache-Control': 'no-store'})
        try:
            async with limiter.kdf_slots:
                result = await asyncio.to_thread(registry.create, request.username, request.password.get_secret_value())
        except (ValueError, sqlite3.IntegrityError):
            raise HTTPException(409, 'Username unavailable or invalid registration') from None
        return JSONResponse(result, 201, headers={'Cache-Control':'no-store'})


class Note(BaseModel):
    model_config = ConfigDict(extra='forbid')
    title: str = Field(min_length=1, max_length=200)
    content: str = Field(min_length=1, max_length=65536)


def init_user_data(db):
    with db.connect() as c:
        c.execute('CREATE TABLE IF NOT EXISTS library_notes(id TEXT PRIMARY KEY,title TEXT NOT NULL,content TEXT NOT NULL,created_at TEXT NOT NULL)')
        c.execute('CREATE TABLE IF NOT EXISTS interaction_inputs(request_id TEXT PRIMARY KEY,session_id TEXT,message TEXT NOT NULL,created_at TEXT NOT NULL)')
        c.execute('CREATE TABLE IF NOT EXISTS interaction_outputs(request_id TEXT PRIMARY KEY,session_id TEXT,answer TEXT NOT NULL,finish_reason TEXT,created_at TEXT NOT NULL)')
        for table in ('interaction_inputs', 'interaction_outputs'):
            existing = {r['name'] for r in c.execute(f'PRAGMA table_info({table})')}
            for name in ('task_id', 'agent_id', 'step_id', 'employee_version', 'source', 'status'):
                if name not in existing:
                    c.execute(f'ALTER TABLE {table} ADD COLUMN {name} TEXT')
        c.execute('''CREATE TABLE IF NOT EXISTS platform_events(
            id TEXT PRIMARY KEY, created_at TEXT NOT NULL, kind TEXT NOT NULL, status TEXT NOT NULL,
            request_id TEXT, session_id TEXT REFERENCES sessions(id) ON DELETE CASCADE,
            task_id TEXT REFERENCES tasks(id) ON DELETE CASCADE, agent_id TEXT, step_id TEXT,
            employee_version TEXT, source TEXT NOT NULL, details TEXT NOT NULL)''')
        c.execute('CREATE INDEX IF NOT EXISTS ix_platform_events_task ON platform_events(task_id,created_at)')
        c.execute('CREATE INDEX IF NOT EXISTS ix_platform_events_request ON platform_events(request_id)')
        c.execute('''CREATE TRIGGER IF NOT EXISTS delete_task_interactions AFTER DELETE ON tasks BEGIN
            DELETE FROM interaction_inputs WHERE task_id=OLD.id;
            DELETE FROM interaction_outputs WHERE task_id=OLD.id;
            END''')
        c.execute('''CREATE TRIGGER IF NOT EXISTS delete_interaction_events AFTER DELETE ON interaction_inputs BEGIN
            DELETE FROM platform_events WHERE request_id=OLD.request_id;
            END''')
        # A process restart must not silently turn an unfinished input into success.
        pending = list(c.execute('''SELECT i.request_id,i.session_id FROM interaction_inputs i
            LEFT JOIN interaction_outputs o USING(request_id) WHERE o.request_id IS NULL'''))
        for row in pending:
            terminal = c.execute("SELECT status FROM traces WHERE request_id=? AND kind IN ('chat.failed','chat.cancelled') ORDER BY id DESC LIMIT 1", (row['request_id'],)).fetchone()
            status = terminal['status'] if terminal else 'interrupted'
            c.execute('''INSERT INTO interaction_outputs(request_id,session_id,answer,finish_reason,created_at,status,source)
                         VALUES(?,?,?,?,?,?,?)''', (row['request_id'], row['session_id'], '', status, now(), status, 'brain.recovery'))
    init_library(db)
    init_settings(db)


def record_input(db, request_id, session_id, message, *, task_id=None, agent_id=None,
                 step_id=None, employee_version=None, source='brain.chat'):
    with db.connect() as c:
        c.execute('''INSERT INTO interaction_inputs(request_id,session_id,message,created_at,
            task_id,agent_id,step_id,employee_version,source,status) VALUES(?,?,?,?,?,?,?,?,?,?)''',
            (request_id,session_id,redact(message),now(),task_id,agent_id,step_id,
             dump(employee_version) if employee_version is not None else None,source,'received'))


def record_output(db, request_id, session_id, answer, finish_reason, *, task_id=None,
                  agent_id=None, step_id=None, employee_version=None, source='brain.chat'):
    status = ('ok' if answer.strip() else 'incomplete') if finish_reason == 'stop' else (
        finish_reason if finish_reason in ('failed', 'cancelled', 'interrupted') else 'incomplete')
    with db.connect() as c:
        c.execute('''INSERT INTO interaction_outputs(request_id,session_id,answer,finish_reason,created_at,
            task_id,agent_id,step_id,employee_version,source,status) VALUES(?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(request_id) DO NOTHING''',
            (request_id,session_id,redact(answer),finish_reason,now(),task_id,agent_id,step_id,
             dump(employee_version) if employee_version is not None else None,source,status))


def record_event(db, kind, status, *, source, request_id=None, session_id=None, task_id=None,
                 agent_id=None, step_id=None, employee_version=None, details=None):
    """C/D server-side integration seam. No public endpoint accepts trusted events.

    source identifies the producer, e.g. tools.workspace or planner.team. Use
    decision_summary for a summary; provider_reasoning only with explicit provider
    provenance and storage permission. Tenant identity comes solely from db.
    """
    if not kind or not source or len(kind) > 100 or len(source) > 100:
        raise ValueError('Invalid event provenance')
    if status not in ('received', 'running', 'ok', 'failed', 'cancelled', 'interrupted', 'incomplete', 'timeout', 'scheduled'):
        raise ValueError('Invalid event status')
    details = details or {}
    if 'provider_reasoning' in details and not (
            details.get('provider') and details.get('reasoning_storage_allowed') is True):
        raise ValueError('Provider reasoning requires provenance and storage permission')
    payload = dump(redact(details))
    if len(payload.encode('utf-8')) > 65536:
        raise ValueError('Event exceeds 64 KiB')
    eid = uid()
    with db.connect() as c:
        for table, value in (('sessions', session_id), ('tasks', task_id)):
            if value is not None and not c.execute(f'SELECT 1 FROM {table} WHERE id=?', (value,)).fetchone():
                raise ValueError('Unknown account resource')
        if step_id is not None and not c.execute('SELECT 1 FROM steps WHERE task_id=? AND id=? AND agent_id=?', (task_id, step_id, agent_id)).fetchone():
            raise ValueError('Unknown task step or employee')
        c.execute('INSERT INTO platform_events VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
                  (eid,now(),kind,status,request_id,session_id,task_id,agent_id,step_id,
                   dump(employee_version) if employee_version is not None else None,source,payload))
    return eid


def search_notes(db, query='', limit=50):
    return search_library(db, query, limit)


def install_data(app, db, auth):
    install_library(app, db, auth)
    install_settings(app, db, auth)
    @app.get('/api/workbench/library', dependencies=auth)
    async def notes(q: str = ''):
        return {'items': search_notes(db, q[:200])}

    @app.post('/api/workbench/library', dependencies=auth, status_code=201)
    async def add_note(note: Note):
        if len(note.content.encode('utf-8')) > 65536:
            raise HTTPException(413, 'Text exceeds 64 KiB')
        nid = store_document(db, note.title, [{'text': note.content, 'locator': 'text'}])
        return {'id':nid}

    @app.get('/api/workbench/library/{note_id}', dependencies=auth)
    async def note(note_id: str):
        with db.connect() as c:
            r = c.execute('SELECT * FROM library_notes WHERE id=?',(note_id,)).fetchone()
        if not r:
            raise HTTPException(404,'Note not found')
        return dict(r)

    @app.delete('/api/workbench/library/{note_id}', dependencies=auth)
    async def remove_note(note_id: str):
        with db.connect() as c:
            if c.execute('DELETE FROM library_notes WHERE id=?',(note_id,)).rowcount != 1:
                raise HTTPException(404,'Note not found')
        return {'deleted': True}

    @app.get('/api/workbench/export', dependencies=auth)
    async def export(format: Literal['jsonl', 'json', 'csv'] = 'jsonl',
                     since: datetime | None = None, until: datetime | None = None,
                     task_id: str | None = None, session_id: str | None = None):
        return export_response(db, format, since, until, task_id, session_id)


