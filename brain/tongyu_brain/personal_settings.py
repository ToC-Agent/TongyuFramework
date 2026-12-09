"""Explicitly managed personal memory, preferences, feedback and consent."""
from fastapi import HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from .db import now, uid
from .redaction import redact


class PersonalValue(BaseModel):
    model_config = ConfigDict(extra='forbid')
    content: str = Field(min_length=1, max_length=8000)


class Feedback(BaseModel):
    model_config = ConfigDict(extra='forbid')
    request_id: str = Field(pattern=r'^[a-f0-9]{32}$')
    rating: int = Field(ge=-1, le=1, strict=True)
    comment: str = Field(default='', max_length=4000)


class Consent(BaseModel):
    model_config = ConfigDict(extra='forbid')
    training: StrictBool


def init_settings(db):
    with db.connect() as c:
        for table in ('personal_preferences', 'personal_memories'):
            c.execute(f'''CREATE TABLE IF NOT EXISTS {table}(
                id TEXT PRIMARY KEY,content TEXT NOT NULL,created_at TEXT NOT NULL,updated_at TEXT NOT NULL)''')
        c.execute('''CREATE TABLE IF NOT EXISTS personal_feedback(
            id TEXT PRIMARY KEY,request_id TEXT UNIQUE NOT NULL,
            session_id TEXT REFERENCES sessions(id) ON DELETE CASCADE,
            rating INTEGER NOT NULL,comment TEXT NOT NULL,created_at TEXT NOT NULL,updated_at TEXT NOT NULL)''')
        c.execute('''CREATE TABLE IF NOT EXISTS personal_consent(
            id TEXT PRIMARY KEY,training INTEGER NOT NULL,created_at TEXT NOT NULL,updated_at TEXT NOT NULL)''')


def install_settings(app, db, auth):
    @app.get('/api/workbench/memories', dependencies=auth)
    async def memories(q: str = Query(default='', max_length=200), limit: int = Query(default=100, ge=1, le=500)):
        with db.connect() as c:
            return {'items': [dict(r) for r in c.execute('SELECT * FROM personal_memories WHERE instr(lower(content),lower(?))>0 ORDER BY updated_at DESC LIMIT ?', (q,limit))]}

    def put_value(table, key, content, maximum, must_exist=False):
        stamp = now()
        with db.connect() as c:
            c.execute('BEGIN IMMEDIATE')
            exists = c.execute(f'SELECT 1 FROM {table} WHERE id=?', (key,)).fetchone()
            if must_exist and not exists:
                raise HTTPException(404, 'Record not found')
            if not exists and c.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0] >= maximum:
                raise HTTPException(409, 'Personal data quota reached')
            c.execute(f'''INSERT INTO {table} VALUES(?,?,?,?) ON CONFLICT(id) DO UPDATE
                SET content=excluded.content,updated_at=excluded.updated_at''', (key,redact(content),stamp,stamp))
        return {'id': key, 'updated_at': stamp}

    def remove(table, key):
        with db.connect() as c:
            if not c.execute(f'DELETE FROM {table} WHERE id=?', (key,)).rowcount:
                raise HTTPException(404, 'Record not found')
        return {'deleted': True}

    @app.post('/api/workbench/memories', dependencies=auth, status_code=201)
    async def add_memory(value: PersonalValue):
        return put_value('personal_memories', uid(), value.content, 1000)

    @app.put('/api/workbench/memories/{memory_id}', dependencies=auth)
    async def update_memory(memory_id: str, value: PersonalValue):
        return put_value('personal_memories', memory_id, value.content, 1000, True)

    @app.delete('/api/workbench/memories/{memory_id}', dependencies=auth)
    async def delete_memory(memory_id: str):
        return remove('personal_memories', memory_id)

    @app.get('/api/workbench/preferences', dependencies=auth)
    async def preferences():
        with db.connect() as c:
            return {'items': [dict(r) for r in c.execute('SELECT * FROM personal_preferences ORDER BY id')]}

    @app.put('/api/workbench/preferences/{key}', dependencies=auth)
    async def preference(key: str, value: PersonalValue):
        if not 1 <= len(key) <= 64 or not all(ch.isalnum() or ch in '_.-' for ch in key):
            raise HTTPException(422, 'Invalid preference key')
        return put_value('personal_preferences', key, value.content, 64)

    @app.delete('/api/workbench/preferences/{key}', dependencies=auth)
    async def delete_preference(key: str):
        return remove('personal_preferences', key)

    @app.get('/api/workbench/feedback', dependencies=auth)
    async def feedback_items(limit: int = Query(default=100, ge=1, le=500)):
        with db.connect() as c:
            return {'items': [dict(r) for r in c.execute('SELECT * FROM personal_feedback ORDER BY updated_at DESC LIMIT ?', (limit,))]}

    @app.put('/api/workbench/feedback', dependencies=auth)
    async def feedback(value: Feedback):
        with db.connect() as c:
            c.execute('BEGIN IMMEDIATE')
            row = c.execute('SELECT session_id FROM interaction_inputs WHERE request_id=?', (value.request_id,)).fetchone()
            if not row:
                raise HTTPException(404, 'Request not found')
            stamp = now()
            c.execute('''INSERT INTO personal_feedback VALUES(?,?,?,?,?,?,?) ON CONFLICT(request_id)
                DO UPDATE SET rating=excluded.rating,comment=excluded.comment,updated_at=excluded.updated_at''',
                (uid(),value.request_id,row['session_id'],value.rating,redact(value.comment),stamp,stamp))
            fid = c.execute('SELECT id FROM personal_feedback WHERE request_id=?', (value.request_id,)).fetchone()[0]
        return {'id': fid}

    @app.delete('/api/workbench/feedback/{feedback_id}', dependencies=auth)
    async def delete_feedback(feedback_id: str):
        return remove('personal_feedback', feedback_id)

    @app.get('/api/workbench/consent', dependencies=auth)
    async def consent():
        with db.connect() as c:
            row = c.execute("SELECT training,updated_at FROM personal_consent WHERE id='training'").fetchone()
        return {'training': bool(row['training']) if row else False,
                'updated_at': row['updated_at'] if row else None, 'policy_version': 1}

    @app.put('/api/workbench/consent', dependencies=auth)
    async def set_consent(value: Consent):
        stamp = now()
        with db.connect() as c:
            c.execute('''INSERT INTO personal_consent VALUES('training',?,?,?) ON CONFLICT(id)
                DO UPDATE SET training=excluded.training,updated_at=excluded.updated_at''', (int(value.training),stamp,stamp))
            db.record('consent.updated', 'ok', details={'training': value.training, 'policy_version': 1}, conn=c)
        # This flag alone starts no collection, aggregation or model training.
        return {'training': value.training, 'updated_at': stamp, 'policy_version': 1}
