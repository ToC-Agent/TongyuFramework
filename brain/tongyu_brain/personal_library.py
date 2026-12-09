"""Account-local document chunks, citations and bounded lexical retrieval."""
import asyncio
import json
import os
import re
import sys
from pathlib import Path

from fastapi import HTTPException, Request, Query

from .db import uid, now

MAX_UPLOAD = 8 * 1024 * 1024
PARSER_SLOTS = asyncio.Semaphore(2)


def init_library(db):
    with db.connect() as c:
        c.execute('''CREATE TABLE IF NOT EXISTS library_chunks(
            id TEXT PRIMARY KEY,note_id TEXT NOT NULL REFERENCES library_notes(id) ON DELETE CASCADE,
            locator TEXT NOT NULL,content TEXT NOT NULL)''')
        c.execute('CREATE INDEX IF NOT EXISTS ix_chunks_note ON library_chunks(note_id)')


def store_document(db, title, sections):
    content = '\n'.join(s['text'] for s in sections)
    size = len(content.encode('utf-8'))
    if size > 2 * 1024 * 1024:
        raise HTTPException(413, 'Extracted text exceeds 2 MiB')
    nid = uid()
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        count, stored = c.execute('SELECT COUNT(*),COALESCE(SUM(length(CAST(content AS BLOB))),0) FROM library_notes').fetchone()
        if count >= 500 or stored + size > 32 * 1024 * 1024:
            raise HTTPException(409, 'Personal library quota reached')
        c.execute('INSERT INTO library_notes VALUES(?,?,?,?)', (nid,title,content,now()))
        for section in sections:
            for start in range(0, len(section['text']), 1000):
                text = section['text'][start:start + 1200]
                if text.strip():
                    c.execute('INSERT INTO library_chunks VALUES(?,?,?,?)',
                              (uid(),nid,section['locator'] + f':char:{start}',text))
        db.record('library.created', 'ok', details={'note_id': nid}, conn=c)
    return nid


def search_library(db, query='', limit=50):
    limit = max(1, min(limit, 50))
    with db.connect() as c:
        if not query.strip():
            return [dict(r) for r in c.execute('SELECT id,title,created_at,substr(content,1,200) AS preview FROM library_notes ORDER BY created_at DESC LIMIT ?', (limit,))]
        terms = re.findall(r'[^\s,，;；]+', query.casefold()[:200])[:8]
        clauses = ' OR '.join('(instr(lower(c.content),?)>0 OR instr(lower(n.title),?)>0)' for _ in terms)
        params = [t for term in terms for t in (term,term)]
        # At most 32 MiB/account; return source-specific excerpts, never another
        # account's index or text. Existing notes remain searchable after upgrade.
        rows = c.execute(f'''SELECT n.id,n.title,n.created_at,c.id AS chunk_id,c.locator,c.content AS preview
            FROM library_chunks c JOIN library_notes n ON n.id=c.note_id WHERE {clauses}
            ORDER BY n.created_at DESC,c.rowid LIMIT ?''', (*params,limit)) if terms else []
        result = [{**dict(r), 'citation': f"library:{r['id']}:{r['chunk_id']}",
                   'source_url': f"/api/workbench/library/{r['id']}/chunks/{r['chunk_id']}"} for r in rows]
        if len(result) < limit:
            for row in c.execute('''SELECT id,title,created_at,substr(content,1,1200) AS preview FROM library_notes n
                WHERE NOT EXISTS(SELECT 1 FROM library_chunks c WHERE c.note_id=n.id)
                AND (instr(lower(title),lower(?))>0 OR instr(lower(content),lower(?))>0)
                ORDER BY created_at DESC LIMIT ?''', (query,query,limit-len(result))):
                result.append({**dict(row), 'citation': 'library:' + row['id'],
                               'source_url': '/api/workbench/library/' + row['id']})
        return result


def install_library(app, db, auth):
    @app.post('/api/workbench/library/upload', dependencies=auth, status_code=201)
    async def upload(request: Request, filename: str = Query(min_length=1, max_length=200)):
        # Raw body avoids multipart spooling and filename-controlled paths.
        name = filename.replace('\\', '/').rsplit('/', 1)[-1]
        extension = name.rsplit('.', 1)[-1].lower()
        if extension not in ('txt', 'md', 'pdf', 'docx'):
            raise HTTPException(415, 'Use UTF-8 TXT/MD, PDF or DOCX')
        if PARSER_SLOTS.locked():
            raise HTTPException(429, 'Document parser busy', headers={'Retry-After': '5'})
        async with PARSER_SLOTS:
            content = bytearray()
            async for part in request.stream():
                content.extend(part)
                if len(content) > MAX_UPLOAD:
                    raise HTTPException(413, 'Upload exceeds 8 MiB')
            process = await asyncio.create_subprocess_exec(
                sys.executable, '-I', str(Path(__file__).with_name('document_parser.py')), extension,
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
                env={'LANG': 'C.UTF-8', **({'SYSTEMROOT': os.environ['SYSTEMROOT']} if 'SYSTEMROOT' in os.environ else {})})
            try:
                output, _ = await asyncio.wait_for(process.communicate(bytes(content)), timeout=12)
            except TimeoutError:
                raise HTTPException(422, 'Document extraction timed out') from None
            finally:
                if process.returncode is None:
                    process.kill()
                    await process.wait()
            if process.returncode != 0:
                raise HTTPException(422, 'Document extraction exceeded resource limits')
            try:
                result = json.loads(output)
            except ValueError:
                raise HTTPException(422, 'Document extraction failed') from None
            if 'error' in result:
                raise HTTPException(result['status'], result['error'])
            nid = store_document(db, name, result['sections'])
            return {'id': nid, 'source_url': '/api/workbench/library/' + nid}

    @app.get('/api/workbench/library/{note_id}/chunks/{chunk_id}', dependencies=auth)
    async def chunk(note_id: str, chunk_id: str):
        with db.connect() as c:
            row = c.execute('''SELECT c.*,n.title FROM library_chunks c JOIN library_notes n ON n.id=c.note_id
                WHERE c.note_id=? AND c.id=?''', (note_id,chunk_id)).fetchone()
        if not row:
            raise HTTPException(404, 'Source not found')
        return dict(row)
