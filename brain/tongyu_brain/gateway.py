"""Account gateway. Each user gets a private Database, TaskRunner and DeviceGateway.

The child apps are not mounted at any public URL. This ASGI gateway is their
only ingress, and rewrites the authenticated account bearer to an internal
per-runtime credential. WebSocket devices authenticate separately.
"""
import asyncio
import logging
import re
import secrets
import sqlite3
import time
from collections import deque, Counter
from contextlib import AsyncExitStack, aclosing, asynccontextmanager, closing
from pathlib import Path

from fastapi import FastAPI, Header, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from starlette.datastructures import Headers

from .accounts import AccountRegistry, USERNAME
from .config import ACCOUNTS_DIR, APP_NAME, APP_VERSION, QWEN_MODEL, validate_config
from .qwen_client import QwenClient
from .platform import install_auth
from .catalog import SharedCatalog
from .runtime import Harness
from .devices import hash_token
from .redaction import redact


WS_PATH = re.compile(r'^/ws/users/([a-f0-9]{32})/devices/([a-f0-9]{32})$')


def route_label(path):
    if path.split('?', 1)[0] == '/api/health':
        return '/api/health'
    for prefix in ('/api/auth/', '/api/', '/ws/users/'):
        if path.startswith(prefix):
            return prefix + '*'
    return '/other'


class SafeRequestLog(logging.Filter):
    """Uvicorn must not reintroduce query credentials behind the safe proxy log."""
    def filter(self, record):
        if record.name == 'uvicorn.access':
            if not isinstance(record.args, tuple) or len(record.args) != 5:
                return False
            _, method, path, version, status = record.args
            method = method if method in ('GET','POST','PUT','PATCH','DELETE','HEAD','OPTIONS') else 'OTHER'
            record.args = ('[client]', method, route_label(path), version, status)
        elif isinstance(record.msg, str) and 'WebSocket' in record.msg and isinstance(record.args, tuple):
            record.args = tuple('[client]' if isinstance(arg, tuple) else
                                route_label(arg) if isinstance(arg, str) and arg.startswith('/') else redact(arg)
                                for arg in record.args)
        return True


def bearer(authorization):
    return authorization[7:] if authorization.startswith('Bearer ') else ''


class LoginLimiter:
    def __init__(self):
        self.attempts = deque()
        self.kdf_slots = asyncio.Semaphore(2)

    def allow(self, username):
        now = time.monotonic()
        while self.attempts and self.attempts[0][0] <= now - 60:
            self.attempts.popleft()
        if len(self.attempts) >= 40 or sum(name == username for _, name in self.attempts) >= 6:
            return False
        self.attempts.append((now, username))
        return True


class BoundedModel:
    """Shared provider concurrency limit; no conversation state is shared."""
    def __init__(self, model, concurrency=3, max_pending=24, wait_seconds=30):
        self.provider = model
        self.model = model.model
        self.slots = asyncio.Semaphore(concurrency)
        self.pending = 0
        self.max_pending = max_pending
        self.wait_seconds = wait_seconds

    @asynccontextmanager
    async def slot(self):
        if self.pending >= self.max_pending:
            raise RuntimeError('Model capacity reached')
        self.pending += 1
        acquired = False
        try:
            await asyncio.wait_for(self.slots.acquire(), timeout=self.wait_seconds)
            acquired = True
            yield
        finally:
            if acquired:
                self.slots.release()
            self.pending -= 1

    async def chat(self, *args, **kwargs):
        async with self.slot():
            return await self.provider.chat(*args, **kwargs)

    async def stream_chat(self, *args, **kwargs):
        async with self.slot():
            async with aclosing(self.provider.stream_chat(*args, **kwargs)) as stream:
                async for event in stream:
                    yield event


class Runtime:
    def __init__(self, registry, factory, qwen):
        self.registry, self.factory, self.qwen = registry, factory, qwen
        self.catalog = SharedCatalog(registry.root)
        self.apps = {}
        self.lock = asyncio.Lock()
        self.stack = AsyncExitStack()
        self.http_active = Counter()
        self.ws_active = Counter()
        self.http_limit = 64
        self.account_http_limit = 8
        self.ws_limit = 32
        self.account_ws_limit = 4
        self.runtime_limit = 128

    async def get(self, account_id):
        async with self.lock:
            if account_id not in self.apps:
                if len(self.apps) >= self.runtime_limit:
                    raise HTTPException(503, 'Account runtime capacity reached')
                internal_token = secrets.token_urlsafe(32)
                child = self.factory(db_path=self.registry.db_path(account_id), qwen=self.qwen,
                                     api_token=internal_token, account_id=account_id, catalog=self.catalog)
                await self.stack.enter_async_context(child.router.lifespan_context(child))
                self.apps[account_id] = (child, internal_token)
            return self.apps[account_id]


class AccountRouter:
    def __init__(self, app, runtime):
        self.app = app
        self.runtime = runtime

    async def __call__(self, scope, receive, send):
        kind = scope['type']
        if kind not in ('http', 'websocket'):
            return await self.app(scope, receive, send)
        path = scope['path']
        registry = self.runtime.registry
        if kind == 'websocket':
            match = WS_PATH.fullmatch(path)
            if not match or not registry.get(match[1]):
                await send({'type': 'websocket.close', 'code': 4401})
                return
            # Reject invalid device credentials before creating a resident runtime.
            token = bearer(Headers(scope=scope).get('authorization', ''))
            path_db = registry.db_path(match[1])
            device = None
            if 32 <= len(token) <= 128 and path_db.is_file():
                with closing(sqlite3.connect(path_db.as_uri() + '?mode=ro', uri=True)) as c:
                    if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='devices'").fetchone():
                        device = c.execute('SELECT token_hash FROM devices WHERE id=?', (match[2],)).fetchone()
            if not device or not secrets.compare_digest(device[0], hash_token(token)):
                await send({'type': 'websocket.close', 'code': 4401})
                return
            active = self.runtime.ws_active
            if sum(active.values()) >= self.runtime.ws_limit or active[match[1]] >= self.runtime.account_ws_limit:
                await send({'type': 'websocket.close', 'code': 4429})
                return
            child_path = '/ws/devices/' + match[2]
            # Child's device token check is still mandatory. Do not replace it.
            active[match[1]] += 1
            try:
                try:
                    child, _ = await self.runtime.get(match[1])
                except HTTPException:
                    await send({'type': 'websocket.close', 'code': 4429})
                    return
                return await child({**scope, 'path': child_path, 'raw_path': child_path.encode()}, receive, send)
            finally:
                active[match[1]] -= 1
                if not active[match[1]]:
                    del active[match[1]]
        public = path in ('/api/health', '/api/auth/register', '/api/auth/login') or not path.startswith('/api/')
        auth = Headers(scope=scope).get('authorization', '')
        identity = None if public else registry.authenticate(bearer(auth))
        if not public and not identity:
            return await JSONResponse({'detail': 'Unauthorized'}, 401, headers={'Cache-Control': 'no-store'})(scope, receive, send)
        if any(path == p or path.startswith(p + '/') for p in ('/api/admin', '/api/system', '/api/config', '/api/catalog/publish')):
            return await JSONResponse({'detail': 'Forbidden'}, 403)(scope, receive, send)

        key = identity['account_id'] if identity else 'anonymous'
        active = self.runtime.http_active
        if sum(active.values()) >= self.runtime.http_limit or active[key] >= self.runtime.account_http_limit:
            return await JSONResponse({'detail': 'Request capacity reached'}, 429,
                                      headers={'Retry-After': '1', 'Cache-Control': 'no-store'})(scope, receive, send)

        async def private_send(message):
            if message['type'] == 'http.response.start':
                values = [(k, v) for k, v in message.get('headers', []) if k.lower() != b'cache-control']
                cache = b'no-store' if path.startswith('/api/auth/') else b'no-store, no-transform'
                message = {**message, 'headers': values + [(b'cache-control', cache),
                                                         (b'x-content-type-options', b'nosniff')]}
            await send(message)

        active[key] += 1
        try:
            # Bound chunked bodies as well as Content-Length before JSON parsing.
            # Uploads use raw bytes; ordinary JSON requests remain small.
            maximum = 8 * 1024 * 1024 if path == '/api/workbench/library/upload' else 256 * 1024
            body = bytearray()
            async def read_body():
                while True:
                    message = await receive()
                    if message['type'] == 'http.disconnect':
                        return False
                    body.extend(message.get('body', b''))
                    if len(body) > maximum:
                        raise HTTPException(413, 'Request body too large')
                    if not message.get('more_body', False):
                        return True
            length = Headers(scope=scope).get('content-length')
            if length is not None:
                try:
                    size = int(length)
                except ValueError:
                    raise HTTPException(400, 'Invalid Content-Length') from None
                if size < 0:
                    raise HTTPException(400, 'Invalid Content-Length')
                if size > maximum:
                    raise HTTPException(413, 'Request body too large')
            try:
                connected = await asyncio.wait_for(read_body(), timeout=15)
            except TimeoutError:
                raise HTTPException(408, 'Request body timeout') from None
            if not connected:
                return
            consumed = False
            async def replay():
                nonlocal consumed
                if not consumed:
                    consumed = True
                    return {'type': 'http.request', 'body': bytes(body), 'more_body': False}
                return await receive()
            if path.startswith('/api/auth/') or public:
                return await self.app(scope, replay, private_send)
            child, internal_token = await self.runtime.get(identity['account_id'])
            headers = [(k, v) for k, v in scope['headers'] if k.lower() != b'authorization']
            headers.append((b'authorization', ('Bearer ' + internal_token).encode()))
            return await child({**scope, 'headers': headers}, replay, private_send)
        except HTTPException as exc:
            return await JSONResponse({'detail': exc.detail}, exc.status_code,
                                      headers={'Cache-Control': 'no-store'})(scope, receive, send)
        finally:
            active[key] -= 1
            if not active[key]:
                del active[key]


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    username: str = Field(min_length=3, max_length=48, pattern=USERNAME.pattern)
    password: SecretStr = Field(min_length=1, max_length=128)


def create_gateway(factory, accounts_dir=None, qwen=None):
    for name in ('uvicorn.access', 'uvicorn.error'):
        logger = logging.getLogger(name)
        if not any(isinstance(f, SafeRequestLog) for f in logger.filters):
            logger.addFilter(SafeRequestLog())
    registry = AccountRegistry(accounts_dir or ACCOUNTS_DIR)
    runtime = Runtime(registry, factory, Harness(BoundedModel(qwen or QwenClient())))
    limiter = LoginLimiter()

    @asynccontextmanager
    async def lifespan(app):
        if qwen is None:
            validate_config(require_legacy_token=False)
        registry.init()
        runtime.catalog.read()
        async with runtime.stack:
            # Restore pending schedules even if the user has not logged in since restart.
            for user in registry.list():
                path = registry.db_path(user['account_id'])
                if not path.is_file():
                    continue
                with closing(sqlite3.connect(path)) as c:
                    exists = c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='schedules'").fetchone()
                    pending = exists and c.execute("SELECT 1 FROM schedules WHERE status IN ('scheduled','dispatching') LIMIT 1").fetchone()
                if pending:
                    await runtime.get(user['account_id'])
            yield

    app = FastAPI(title=APP_NAME, version=APP_VERSION, lifespan=lifespan)
    app.state.registry = registry
    app.state.runtime = runtime
    app.add_middleware(AccountRouter, runtime=runtime)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request, exc):
        # Pydantic validation errors can echo inputs. Never echo login passwords.
        return JSONResponse({'detail': 'Invalid request'}, status_code=422, headers={'Cache-Control': 'no-store'})

    def require_account(authorization):
        account = registry.authenticate(bearer(authorization))
        if account is None:
            raise HTTPException(401, 'Unauthorized', headers={'Cache-Control': 'no-store'})
        return account

    install_auth(app, registry, limiter)

    @app.get('/api/health')
    async def health():
        return {'service': APP_NAME, 'version': APP_VERSION, 'status': 'online', 'model': getattr(qwen, 'model', QWEN_MODEL),
                'authentication': 'account_password'}

    @app.post('/api/auth/login')
    async def login(request: LoginRequest):
        if not limiter.allow(request.username.lower()):
            raise HTTPException(429, 'Too many login attempts. Try again in one minute.', headers={'Retry-After': '60', 'Cache-Control': 'no-store'})
        async with limiter.kdf_slots:
            account = await asyncio.to_thread(registry.login, request.username, request.password.get_secret_value())
        if account is None:
            raise HTTPException(401, 'Invalid username or password', headers={'Cache-Control': 'no-store'})
        return JSONResponse(account, headers={'Cache-Control': 'no-store'})

    @app.get('/api/auth/me')
    async def me(authorization: str = Header(default='')):
        return JSONResponse(require_account(authorization), headers={'Cache-Control': 'no-store'})

    @app.post('/api/auth/logout')
    async def logout(authorization: str = Header(default='')):
        require_account(authorization)
        registry.logout(bearer(authorization))
        return JSONResponse({'logged_out': True}, headers={'Cache-Control': 'no-store'})

    @app.get('/studio', response_class=HTMLResponse, include_in_schema=False)
    async def studio():
        return HTMLResponse(Path(__file__).with_name('studio.html').read_text(encoding='utf-8'),
                            headers={'Cache-Control': 'no-store', 'X-Frame-Options': 'DENY', 'Referrer-Policy': 'no-referrer'})

    # Child routes are documented, but cannot be called without account authentication.
    root_openapi = app.openapi
    schema_cache = None

    def openapi():
        nonlocal schema_cache
        if schema_cache is None:
            schema = root_openapi()
            child = factory(qwen=qwen, api_token='documentation-only-internal')
            sub = child.openapi()
            schema['paths'].update({p: v for p, v in sub['paths'].items() if p != '/api/health'})
            schema.setdefault('components', {}).setdefault('schemas', {}).update(sub.get('components', {}).get('schemas', {}))
            schema['components'].setdefault('securitySchemes', {})['AccountBearer'] = {'type': 'http', 'scheme': 'bearer'}
            for path, methods in schema['paths'].items():
                if path not in ('/api/auth/login', '/api/auth/register', '/api/health'):
                    for operation in methods.values():
                        operation['security'] = [{'AccountBearer': []}]
                        operation['parameters'] = [p for p in operation.get('parameters', []) if p.get('name') != 'authorization']
            schema_cache = schema
        return schema_cache

    app.openapi = openapi
    return app
