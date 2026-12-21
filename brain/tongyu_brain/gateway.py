"""Account gateway. Each user gets a private Database, TaskRunner and DeviceGateway.

The child apps are not mounted at any public URL. This ASGI gateway is their
only ingress, and rewrites the authenticated account bearer to an internal
per-runtime credential. WebSocket devices authenticate separately.
"""
import asyncio
import re
import secrets
import sqlite3
import time
from collections import deque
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


WS_PATH = re.compile(r'^/ws/users/([a-f0-9]{32})/devices/([a-f0-9]{32})$')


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
    def __init__(self, model, concurrency=3):
        self.provider = model
        self.model = model.model
        self.slots = asyncio.Semaphore(concurrency)

    async def chat(self, *args, **kwargs):
        async with self.slots:
            return await self.provider.chat(*args, **kwargs)

    async def stream_chat(self, *args, **kwargs):
        async with self.slots:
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

    async def get(self, account_id):
        async with self.lock:
            if account_id not in self.apps:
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
            child, _ = await self.runtime.get(match[1])
            child_path = '/ws/devices/' + match[2]
            # Child's device token check is still mandatory. Do not replace it.
            return await child({**scope, 'path': child_path, 'raw_path': child_path.encode()}, receive, send)
        if path == '/api/health' or path.startswith('/api/auth/') or not path.startswith('/api/'):
            return await self.app(scope, receive, send)
        auth = Headers(scope=scope).get('authorization', '')
        identity = registry.authenticate(bearer(auth))
        if not identity:
            return await JSONResponse({'detail': 'Unauthorized'}, 401, headers={'Cache-Control': 'no-store'})(scope, receive, send)
        child, internal_token = await self.runtime.get(identity['account_id'])
        headers = [(k, v) for k, v in scope['headers'] if k.lower() != b'authorization']
        headers.append((b'authorization', ('Bearer ' + internal_token).encode()))

        async def private_send(message):
            if message['type'] == 'http.response.start':
                values = [(k, v) for k, v in message.get('headers', []) if k.lower() != b'cache-control']
                message = {**message, 'headers': values + [(b'cache-control', b'no-store, no-transform')]}
            await send(message)

        return await child({**scope, 'headers': headers}, receive, private_send)


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    username: str = Field(min_length=3, max_length=48, pattern=USERNAME.pattern)
    password: SecretStr = Field(min_length=1, max_length=128)


def create_gateway(factory, accounts_dir=None, qwen=None):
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
    from .agent_platform_sync import install_gateway as install_external_agents_gateway
    install_external_agents_gateway(app, registry)
    return app
