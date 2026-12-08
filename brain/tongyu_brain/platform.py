"""B owns: direct account registration, account-scoped data & library.
Existing AccountRouter supplies trusted tenant context, never accept account_id from UI.
"""
import asyncio
import json
import sqlite3
from fastapi import HTTPException
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from .db import now, uid, dump


class RegisterRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    username: str = Field(min_length=3, max_length=48, pattern=r'^[a-zA-Z0-9_.-]+$')
    password: SecretStr = Field(min_length=12, max_length=128)


def install_auth(app, registry, limiter):
    @app.post('/api/auth/register', status_code=201)
    async def register(request: RegisterRequest):
        if not limiter.allow(request.username.lower()):
            raise HTTPException(429, 'Too many attempts')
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


def record_input(db, request_id, session_id, message):
    with db.connect() as c:
        c.execute('INSERT INTO interaction_inputs VALUES(?,?,?,?)', (request_id,session_id,message,now()))


def record_output(db, request_id, session_id, answer, finish_reason):
    with db.connect() as c:
        c.execute('INSERT INTO interaction_outputs VALUES(?,?,?,?,?)', (request_id,session_id,answer,finish_reason,now()))


def search_notes(db, query='', limit=50):
    with db.connect() as c:
        return [dict(r) for r in c.execute('SELECT id,title,created_at,substr(content,1,200) AS preview FROM library_notes WHERE instr(lower(title),lower(?))>0 OR instr(lower(content),lower(?))>0 ORDER BY created_at DESC LIMIT ?', (query,query,limit))]


def install_data(app, db, auth):
    @app.get('/api/workbench/library', dependencies=auth)
    async def notes(q: str = ''):
        return {'items': search_notes(db, q[:200])}

    @app.post('/api/workbench/library', dependencies=auth, status_code=201)
    async def add_note(note: Note):
        if len(note.content.encode('utf-8')) > 65536:
            raise HTTPException(413, 'Text exceeds 64 KiB')
        nid = uid()
        with db.connect() as c:
            c.execute('INSERT INTO library_notes VALUES(?,?,?,?)', (nid,note.title,note.content,now()))
            db.record('library.created','ok',details={'note_id':nid},conn=c)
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
    async def export():
        # One read-only snapshot; explicit allowlist. No account/credential/device-token tables.
        # Free-form user text may contain private information; export is personal, not training consent.
        queries = {
            'interaction_input':'SELECT request_id,session_id,message,created_at FROM interaction_inputs ORDER BY rowid',
            'interaction_turn':'SELECT request_id,session_id,user_text,assistant_text,created_at FROM turns ORDER BY id',
            'interaction_output':'SELECT request_id,session_id,answer,finish_reason,created_at FROM interaction_outputs ORDER BY rowid',
            'task':'SELECT id,instruction,status,plan,result,error,created_at,updated_at FROM tasks ORDER BY created_at',
            'employee_step':'SELECT task_id,id,agent_id,instruction,deps,status,result,error FROM steps ORDER BY task_id,rowid',
            'trace':'SELECT id,timestamp,kind,status,session_id,request_id,task_id,agent_id,details FROM traces ORDER BY id',
        }
        def rows():
            with db.connect() as c:
                c.execute('BEGIN')
                for kind, sql in queries.items():
                    for row in c.execute(sql):
                        item = dict(row)
                        for key in ('plan','deps','details'):
                            if item.get(key) is not None:
                                item[key] = json.loads(item[key])
                        yield dump({'schema_version':1,'account_id':db.account_id,'record_type':kind,'data':item})+'\n'
        return StreamingResponse(rows(), media_type='application/x-ndjson', headers={'Cache-Control':'no-store','Content-Disposition':'attachment; filename="tongyu-personal.jsonl"'})


