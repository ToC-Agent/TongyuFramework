"""Streaming, allowlisted export from one account's SQLite snapshot."""
import csv
import io
import json
from datetime import datetime
from typing import Literal

from fastapi import HTTPException
from fastapi.responses import StreamingResponse

from .db import dump
from .redaction import redact


# Names are constants, never SQL supplied by the caller. Each view provides the
# same correlation columns; NULL means the producer did not supply that fact.
QUERIES = {
    'interaction_input': 'SELECT * FROM interaction_inputs',
    'interaction_output': 'SELECT * FROM interaction_outputs',
    'interaction_turn': 'SELECT request_id,session_id,user_text,assistant_text,created_at FROM turns',
    'task': 'SELECT id AS task_id,instruction,status,plan,result,error,created_at,updated_at FROM tasks',
    'employee_step': '''SELECT s.task_id,s.id AS step_id,s.agent_id,s.instruction,s.deps,s.status,s.result,s.error,
        COALESCE((SELECT MIN(timestamp) FROM traces r WHERE r.task_id=s.task_id
          AND json_extract(r.details,'$.step_id')=s.id),t.created_at) AS created_at
        FROM steps s JOIN tasks t ON t.id=s.task_id''',
    'trace': 'SELECT id,timestamp,kind,status,session_id,request_id,task_id,agent_id,details FROM traces',
    'event': 'SELECT * FROM platform_events',
    'library_note': 'SELECT id,title,content,created_at FROM library_notes',
    'memory': 'SELECT id,content,created_at,updated_at FROM personal_memories',
    'preference': 'SELECT id,content,created_at,updated_at FROM personal_preferences',
    'feedback': 'SELECT id,request_id,session_id,rating,comment,created_at,updated_at FROM personal_feedback',
    'consent': 'SELECT training,created_at,updated_at FROM personal_consent',
}
CORRELATION = ('request_id', 'session_id', 'task_id', 'agent_id', 'step_id', 'employee_version')
CSV_FIELDS = ('schema_version', 'account_id', 'record_type', 'source', 'timestamp', *CORRELATION, 'status', 'data')


def normalize_time(value):
    if value is None:
        return None
    if value.tzinfo is None or value.utcoffset() is None:
        raise HTTPException(422, 'Use an ISO 8601 timestamp with a timezone')
    return value.isoformat()


def export_response(db, format: Literal['jsonl', 'json', 'csv'] = 'jsonl',
                    since: datetime | None = None, until: datetime | None = None,
                    task_id: str | None = None, session_id: str | None = None):
    start, end = normalize_time(since), normalize_time(until)
    if since is not None and until is not None and since >= until:
        raise HTTPException(422, 'since must precede until')
    with db.connect() as c:
        for table, key in (('tasks', task_id), ('sessions', session_id)):
            if key is not None and not c.execute(f'SELECT 1 FROM {table} WHERE id=?', (key,)).fetchone():
                raise HTTPException(404, 'Resource not found')

    def records():
        with db.connect() as c:
            c.execute('PRAGMA query_only=ON')
            c.execute('BEGIN')
            for kind, query in QUERIES.items():
                columns = {r[0] for r in c.execute(query + ' LIMIT 0').description}
                time_column = 'timestamp' if 'timestamp' in columns else 'created_at'
                clauses, args = [], []
                skip = False
                for key, value in (('task_id', task_id), ('session_id', session_id)):
                    if value is not None:
                        if key not in columns:
                            skip = True
                            break
                        clauses.append(key + '=?')
                        args.append(value)
                if skip:
                    continue
                for sign, value in (('>=', start), ('<', end)):
                    if value is not None:
                        clauses.append(f'julianday({time_column}) {sign} julianday(?)')
                        args.append(value)
                sql = 'SELECT * FROM (' + query + ')'
                if clauses:
                    sql += ' WHERE ' + ' AND '.join(clauses)
                sql += f' ORDER BY {time_column}'
                for row in c.execute(sql, args):
                    data = dict(row)
                    for key in ('plan', 'deps', 'details', 'employee_version'):
                        if data.get(key) is not None:
                            try:
                                data[key] = json.loads(data[key])
                            except (ValueError, TypeError):
                                pass
                    details = data.get('details') or {}
                    links = {key: data.get(key) for key in CORRELATION}
                    links['step_id'] = links['step_id'] or details.get('step_id')
                    # Version comes from the historical roster, never today's catalog.
                    if links['employee_version'] is None and links['task_id'] and links['agent_id']:
                        roster = c.execute("SELECT details FROM traces WHERE task_id=? AND kind='agent.roster' ORDER BY id LIMIT 1", (links['task_id'],)).fetchone()
                        if roster:
                            agents = json.loads(roster['details']).get('agents', [])
                            links['employee_version'] = next((a.get('catalog_version') for a in agents if a.get('id') == links['agent_id']), None)
                    yield redact({'schema_version': 2, 'account_id': db.account_id,
                                  'record_type': kind, 'source': data.get('source') or 'brain.' + kind,
                                  'timestamp': data.get(time_column), **links,
                                  'status': data.get('status'), 'data': data})

    def body():
        if format == 'json':
            yield '['
            first = True
            for item in records():
                yield ('' if first else ',') + dump(item)
                first = False
            yield ']\n'
        elif format == 'csv':
            out = io.StringIO(newline='')
            writer = csv.DictWriter(out, fieldnames=CSV_FIELDS)
            writer.writeheader()
            yield out.getvalue()
            for item in records():
                out.seek(0)
                out.truncate()
                item['data'] = dump(item['data'])
                for key, value in item.items():
                    if isinstance(value, (dict, list)):
                        item[key] = dump(value)
                    elif isinstance(value, str) and value.lstrip().startswith(('=', '+', '-', '@')):
                        item[key] = "'" + value
                writer.writerow(item)
                yield out.getvalue()
        else:
            for item in records():
                yield dump(item) + '\n'

    media = {'jsonl': 'application/x-ndjson', 'json': 'application/json', 'csv': 'text/csv'}[format]
    return StreamingResponse(body(), media_type=media, headers={
        'Cache-Control': 'no-store, no-transform', 'X-Accel-Buffering': 'no',
        'Content-Disposition': f'attachment; filename="tongyu-personal.{format}"',
        'X-Tongyu-Export-Schema': '2', 'X-Content-Type-Options': 'nosniff'})
