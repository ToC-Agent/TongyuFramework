import asyncio
import json
import logging
import secrets
import time
from collections import defaultdict
from contextlib import aclosing, asynccontextmanager
from pathlib import Path

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException, Query, WebSocket
from fastapi.responses import HTMLResponse, Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from .config import (APP_NAME, APP_VERSION, CONTEXT_TURNS, DB_PATH, QWEN_MODEL,
                     SYSTEM_PROMPT, TONGYU_API_TOKEN, validate_config)
from .db import Database, uid, dump
from .devices import DeviceCommand, DeviceGateway, hash_token
from .orchestrator import Identifier
from .platform import init_user_data, install_data, record_input, record_output
from .runtime import install_capabilities, Harness
from .catalog import SharedCatalog
from .employees import EmployeeRunner, init_schedules, schedule_loop, install_employees
from .qwen_client import QwenClient

logger = logging.getLogger('uvicorn.error')


class RequestModel(BaseModel):
    model_config = ConfigDict(extra='forbid')


class ChatRequest(RequestModel):
    message: str = Field(min_length=1, max_length=20000)
    session_id: str | None = Field(default=None, max_length=64)
    max_tokens: int = Field(default=2048, ge=1, le=8192)
    enable_thinking: bool = False


class SessionRequest(RequestModel):
    title: str = Field(default='New conversation', min_length=1, max_length=200)


class AgentRequest(RequestModel):
    name: str = Field(min_length=1, max_length=100)
    prompt: str = Field(min_length=1, max_length=8000)
    enabled: bool = True


class TaskRequest(RequestModel):
    instruction: str = Field(min_length=1, max_length=20000)


class DeviceRequest(RequestModel):
    name: str = Field(min_length=1, max_length=100)


class FeedbackRequest(RequestModel):
    rating: int = Field(ge=1, le=5)
    request_id: str = Field(pattern=r'^[a-f0-9]{32}$')


def encode_sse(event):
    return f'data: {dump(event)}\n\n'


def create_app(db_path=None, qwen=None, api_token=None, account_id=None, catalog=None):
    db = Database(db_path or DB_PATH, account_id=account_id, catalog=catalog or SharedCatalog())
    model = qwen if isinstance(qwen,Harness) else Harness(qwen or QwenClient())
    token = TONGYU_API_TOKEN if api_token is None else api_token
    locks = defaultdict(asyncio.Lock)
    runner = EmployeeRunner(db, model)
    devices = DeviceGateway(db)

    @asynccontextmanager
    async def lifespan(app):
        if qwen is None and api_token is None:
            validate_config()
        if not token:
            raise RuntimeError('Missing Tongyu token')
        db.init()
        init_user_data(db)
        init_schedules(db)
        scheduler = asyncio.create_task(schedule_loop(db, runner))
        try:
            yield
        finally:
            scheduler.cancel()
            await asyncio.gather(scheduler, return_exceptions=True)
            await runner.shutdown()

    app = FastAPI(title=APP_NAME, version=APP_VERSION, lifespan=lifespan)
    app.state.db = db
    app.state.harness = model

    def require_auth(authorization: str = Header(default='')):
        if not token or not secrets.compare_digest(authorization.encode(), f'Bearer {token}'.encode()):
            raise HTTPException(401, 'Unauthorized')

    auth = [Depends(require_auth)]

    def require_session(sid):
        try:
            return db.session(sid)
        except KeyError:
            raise HTTPException(404, 'Session not found') from None

    def require_task(tid):
        try:
            return db.task(tid)
        except KeyError:
            raise HTTPException(404, 'Task not found') from None

    def messages_for(sid, message):
        history = db.history(sid, CONTEXT_TURNS) if sid else []
        return [{'role': 'system', 'content': SYSTEM_PROMPT}, *history,
                {'role': 'user', 'content': message}]

    def record_start(rid, request, stream):
        record_input(db, rid, request.session_id, request.message)
        db.record('chat.started', 'running', session_id=request.session_id, request_id=rid,
                  details={'stream': stream, 'model': model.model, 'input_chars': len(request.message),
                           'enable_thinking': request.enable_thinking, 'max_tokens': request.max_tokens})

    def finish_chat(rid, request, result, start, stream, first_chunk_ms=None):
        elapsed = round((time.perf_counter() - start) * 1000)
        saved = bool(request.session_id and result['finish_reason'] == 'stop' and result['answer'].strip())
        details = {'model': result['model'], 'usage': result['usage'], 'latency_ms': elapsed,
                   'finish_reason': result['finish_reason'], 'history_saved': saved, 'stream': stream,
                   'output_chars': len(result['answer'])}
        if first_chunk_ms is not None:
            details['first_chunk_ms'] = first_chunk_ms
        record_output(db, rid, request.session_id, result['answer'], result['finish_reason'])
        if saved:
            db.save_turn(request.session_id, rid, request.message, result['answer'], details)
        else:
            status = 'ok' if result['finish_reason'] == 'stop' and result['answer'].strip() else 'incomplete'
            db.record('chat.completed', status, session_id=request.session_id, request_id=rid, details=details)
        logger.info('request_id=%s model=%s latency_ms=%s finish=%s history_saved=%s', rid, result['model'], elapsed, result['finish_reason'], saved)
        return {'request_id': rid, 'session_id': request.session_id, 'latency_ms': elapsed,
                'history_saved': saved, **result}

    def record_failure(rid, request, status, error):
        db.record('chat.' + status, status, session_id=request.session_id, request_id=rid,
                  details={'error_type': type(error).__name__})
        logger.warning('request_id=%s status=%s error_type=%s', rid, status, type(error).__name__)

    @app.get('/api/health')
    async def health():
        return {'service': APP_NAME, 'version': APP_VERSION, 'status': 'online', 'model': model.model}

    @app.post('/api/sessions', dependencies=auth)
    async def create_session(request: SessionRequest | None = None):
        sid = db.create_session((request or SessionRequest()).title)
        return {'session_id': sid, 'status': 'created'}

    @app.get('/api/sessions', dependencies=auth)
    async def list_sessions(limit: int = Query(100, ge=1, le=1000)):
        return {'items': db.list_sessions(limit)}

    @app.get('/api/sessions/{session_id}', dependencies=auth)
    async def get_session(session_id: str, limit: int = Query(1000, ge=1, le=1000)):
        require_session(session_id)
        return db.session_detail(session_id, limit)

    @app.delete('/api/sessions/{session_id}', dependencies=auth)
    async def delete_session(session_id: str):
        require_session(session_id)
        async with locks[session_id]:
            require_session(session_id)
            db.delete_session(session_id)
            with db.connect() as conn:
                conn.execute('DELETE FROM interaction_inputs WHERE session_id=?', (session_id,))
                conn.execute('DELETE FROM interaction_outputs WHERE session_id=?', (session_id,))
        return {'deleted': True, 'session_id': session_id}

    @app.post('/api/chat', dependencies=auth)
    async def chat(request: ChatRequest):
        sid = request.session_id
        if sid is not None:
            require_session(sid)
        lock = locks[sid] if sid else asyncio.Lock()
        rid = uid()
        async with lock:
            if sid is not None:
                require_session(sid)
            start = time.perf_counter()
            record_start(rid, request, False)
            try:
                result = await model.chat(messages_for(sid, request.message), request.max_tokens, request.enable_thinking)
                return finish_chat(rid, request, result, start, False)
            except asyncio.CancelledError as error:
                record_failure(rid, request, 'cancelled', error)
                raise
            except httpx.HTTPStatusError as error:
                record_failure(rid, request, 'failed', error)
                raise HTTPException(502, f'Qwen API HTTP {error.response.status_code}') from None
            except Exception as error:
                record_failure(rid, request, 'failed', error)
                raise HTTPException(502, 'Model request failed') from None

    @app.post('/api/chat/stream', dependencies=auth)
    async def chat_stream(request: ChatRequest):
        sid = request.session_id
        if sid is not None:
            require_session(sid)
        lock = locks[sid] if sid else asyncio.Lock()
        rid = uid()
        base = {'request_id': rid, 'session_id': sid}

        async def generate():
            started = False
            committed = False
            try:
                async with lock:
                    if sid is not None:
                        require_session(sid)
                    start = time.perf_counter()
                    record_start(rid, request, True)
                    started = True
                    yield encode_sse({**base, 'type': 'start', 'model': model.model})
                    chunks = []
                    usage = {}
                    first_ms = None
                    async with aclosing(model.stream_chat(messages_for(sid, request.message), request.max_tokens, request.enable_thinking)) as stream:
                        async for event in stream:
                            event = dict(event)
                            if event['type'] == 'delta':
                                if first_ms is None:
                                    first_ms = round((time.perf_counter() - start) * 1000)
                                chunks.append(event['text'])
                            elif event['type'] == 'usage':
                                usage = event['usage']
                            elif event['type'] == 'done':
                                result = {'model': model.model, 'answer': ''.join(chunks), 'usage': usage,
                                          'finish_reason': event['finish_reason']}
                                finished = finish_chat(rid, request, result, start, True, first_ms)
                                committed = True
                                yield encode_sse({**base, **event, 'latency_ms': finished['latency_ms'],
                                                  'history_saved': finished['history_saved']})
                                return
                            yield encode_sse({**base, **event})
                    raise RuntimeError('Missing done event')
            except (asyncio.CancelledError, GeneratorExit) as error:
                if started and not committed:
                    record_failure(rid, request, 'cancelled', error)
                raise
            except Exception as error:
                if started and not committed:
                    record_failure(rid, request, 'failed', error)
                yield encode_sse({**base, 'type': 'error', 'message': 'Model stream failed'})

        return StreamingResponse(generate(), media_type='text/event-stream', headers={
            'Cache-Control': 'no-cache, no-transform', 'X-Accel-Buffering': 'no'})

    @app.get('/api/traces', dependencies=auth)
    async def traces(after_id: int = Query(0, ge=0), limit: int = Query(100, ge=1, le=1000),
                     kind: str | None = None, session_id: str | None = None, request_id: str | None = None,
                     task_id: str | None = None, agent_id: str | None = None):
        items = db.traces(after_id, limit, kind=kind, session_id=session_id, request_id=request_id,
                          task_id=task_id, agent_id=agent_id)
        return {'items': items, 'next_after_id': items[-1]['id'] if items else after_id}

    @app.get('/api/traces/export', dependencies=auth)
    async def export_traces(after_id: int = Query(0, ge=0), limit: int = Query(1000, ge=1, le=10000),
                            session_id: str | None = None, task_id: str | None = None):
        items = db.traces(after_id, limit, session_id=session_id, task_id=task_id)
        return Response(''.join(dump(item) + '\n' for item in items), media_type='application/x-ndjson',
                        headers={'Content-Disposition': 'attachment; filename="tongyu-traces.jsonl"',
                                 'X-Next-After-ID': str(items[-1]['id'] if items else after_id), 'Cache-Control': 'no-store'})

    @app.get('/api/sessions/{session_id}/export', dependencies=auth)
    async def export_session(session_id: str):
        require_session(session_id)
        # Explicit export of raw dialogue; do not use as training data without review.
        with db.connect() as conn:
            rows = list(conn.execute('SELECT request_id,user_text,assistant_text,created_at FROM turns WHERE session_id=? ORDER BY id', (session_id,)))
        body = ''.join(dump({'account_id': account_id, 'session_id': session_id, **dict(row)}) + '\n' for row in rows)
        return Response(body, media_type='application/x-ndjson', headers={
            'Content-Disposition': 'attachment; filename="tongyu-session.jsonl"', 'Cache-Control': 'no-store'})

    @app.post('/api/feedback', dependencies=auth)
    async def feedback(request: FeedbackRequest):
        matches = db.traces(0, 1, request_id=request.request_id, kind='chat.completed')
        if not matches:
            raise HTTPException(404, 'Chat request not found')
        eid = db.record('user.feedback', 'ok', session_id=matches[0]['session_id'], request_id=request.request_id,
                        details={'rating': request.rating})
        return {'event_id': eid}

    @app.get('/api/agents', dependencies=auth)
    async def list_agents():
        return {'items': db.agents()}

    @app.put('/api/agents/{agent_id}', dependencies=auth)
    async def put_agent(agent_id: Identifier, request: AgentRequest):
        try:
            db.put_agent(agent_id, request.name, request.prompt, request.enabled)
        except ValueError:
            raise HTTPException(403,'Public experts are read-only; copy to a private expert') from None
        return {'agent_id': agent_id, 'updated': True}

    @app.post('/api/tasks', dependencies=auth, status_code=202)
    async def create_task(request: TaskRequest):
        try:
            tid = runner.submit(request.instruction)
        except RuntimeError:
            raise HTTPException(429, 'Task capacity reached') from None
        return {'task_id': tid, 'status': 'queued'}

    @app.get('/api/tasks', dependencies=auth)
    async def list_tasks(limit: int = Query(50, ge=1, le=500)):
        return {'items': db.list_tasks(limit)}

    @app.get('/api/tasks/{task_id}', dependencies=auth)
    async def get_task(task_id: str):
        return require_task(task_id)

    @app.post('/api/tasks/{task_id}/cancel', dependencies=auth)
    async def cancel_task(task_id: str):
        require_task(task_id)
        cancelled = await runner.cancel(task_id)
        return {'task_id': task_id, 'cancelled': cancelled, 'status': require_task(task_id)['status']}

    @app.delete('/api/tasks/{task_id}', dependencies=auth)
    async def delete_task(task_id: str):
        task = require_task(task_id)
        if task['status'] in ('queued', 'planning', 'running') or task_id in runner.jobs:
            raise HTTPException(409, 'Task is still active')
        db.delete_task(task_id)
        return {'deleted': True, 'task_id': task_id}

    @app.post('/api/devices', dependencies=auth)
    async def register_device(request: DeviceRequest):
        device_token = secrets.token_urlsafe(32)
        did = db.create_device(request.name, hash_token(device_token))
        return {'device_id': did, 'device_token': device_token, 'protocol': 1,
                'ws_path': f'/ws/users/{account_id}/devices/{did}' if account_id else f'/ws/devices/{did}'}

    @app.get('/api/devices', dependencies=auth)
    async def list_devices():
        return {'items': [{**d, 'online': d['id'] in devices.online} for d in db.list_devices()]}

    @app.delete('/api/devices/{device_id}', dependencies=auth)
    async def revoke_device(device_id: str):
        try:
            db.delete_device(device_id)
        except KeyError:
            raise HTTPException(404, 'Device not found') from None
        connection = devices.online.get(device_id)
        if connection is not None:
            # Revoke credentials before closing the existing connection.
            try:
                async with connection.lock:
                    await connection.ws.close(code=4401)
            except Exception:
                pass
        return {'revoked': True, 'device_id': device_id}

    @app.websocket('/ws/devices/{device_id}')
    async def device_ws(ws: WebSocket, device_id: str):
        await devices.connect(ws, device_id)

    @app.post('/api/devices/{device_id}/dispatch', dependencies=auth)
    async def dispatch(device_id: str, request: DeviceCommand):
        try:
            db.device(device_id)
            return await devices.dispatch(device_id, request)
        except KeyError:
            raise HTTPException(404, 'Device not found') from None
        except LookupError:
            raise HTTPException(409, 'Device offline') from None
        except ValueError:
            raise HTTPException(422, 'Invalid workspace path') from None
        except TimeoutError:
            raise HTTPException(504, 'Device response timeout') from None
        except RuntimeError:
            raise HTTPException(409, 'Device command unavailable') from None

    @app.get('/studio', response_class=HTMLResponse, include_in_schema=False)
    async def studio():
        return HTMLResponse(Path(__file__).with_name('studio.html').read_text(encoding='utf-8'), headers={'Cache-Control': 'no-store'})

    install_data(app, db, auth)
    install_capabilities(app, db, auth)
    from .agent_platform_sync import install as install_external_agents
    install_external_agents(app, db, auth)
    from .fancyclaw_sync import install as install_fancyclaw_status
    install_fancyclaw_status(app, db, auth)
    install_employees(app, db, runner, auth)
    return app


from .gateway import create_gateway

app = create_gateway(create_app)
