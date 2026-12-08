import asyncio
import hashlib
import secrets
from dataclasses import dataclass, field
from fastapi import WebSocket, WebSocketDisconnect
from pydantic import BaseModel, ConfigDict, Field
from typing import Literal

from .db import uid


class DeviceCommand(BaseModel):
    model_config = ConfigDict(extra='forbid')
    tool: Literal['workspace.list', 'workspace.read_text']
    workspace_id: str = Field(min_length=1, max_length=128)
    path: str = Field(default='.', min_length=1, max_length=512)


class DeviceResult(BaseModel):
    model_config = ConfigDict(extra='forbid')
    type: Literal['result']
    command_id: str
    ok: bool
    output: str = Field(default='', max_length=100000)
    error: str = Field(default='', max_length=512)


def hash_token(token):
    return hashlib.sha256(token.encode()).hexdigest()


@dataclass
class Connection:
    ws: WebSocket
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    pending: dict = field(default_factory=dict)

    async def send(self, data):
        async with self.lock:
            await self.ws.send_json(data)


class DeviceGateway:
    def __init__(self, db):
        self.db = db
        self.online = {}

    async def connect(self, ws, device_id):
        try:
            device = self.db.device(device_id)
        except KeyError:
            await ws.close(code=4401)
            return
        auth = ws.headers.get('authorization', '')
        if not auth.startswith('Bearer ') or not secrets.compare_digest(hash_token(auth[7:]), device['token_hash']):
            await ws.close(code=4401)
            return
        if device_id in self.online:
            await ws.close(code=4409)
            return
        conn = Connection(ws)
        self.online[device_id] = conn
        try:
            await ws.accept()
            await conn.send({'type': 'hello', 'device_id': device_id, 'protocol': 1})
            self.db.record('device.connected', 'ok', details={'device_id': device_id})
            while True:
                event = await ws.receive_json()
                if event.get('type') == 'ping':
                    await conn.send({'type': 'pong'})
                    continue
                result = DeviceResult.model_validate(event)
                future = conn.pending.get(result.command_id)
                if future is not None and not future.done():
                    future.set_result(result.model_dump())
        except WebSocketDisconnect:
            pass
        except Exception:
            try:
                await ws.close(code=4400)
            except Exception:
                pass
        finally:
            self.online.pop(device_id, None)
            for future in conn.pending.values():
                if not future.done():
                    future.set_result({'type': 'result', 'ok': False, 'output': '', 'error': 'Device disconnected'})
            self.db.record('device.disconnected', 'offline', details={'device_id': device_id})

    async def dispatch(self, device_id, command, timeout=30):
        conn = self.online.get(device_id)
        if conn is None:
            raise LookupError('Device offline')
        # The real executor must separately verify workspace permission, resolve
        # symlinks/reparse points, and approve any upload. This is not a sandbox.
        parts = command.path.replace('\\', '/').split('/')
        if command.path.startswith(('/', '\\')) or ':' in command.path or '..' in parts or '\x00' in command.path:
            raise ValueError('Path must be relative to an authorized workspace')
        if len(conn.pending) >= 8:
            raise RuntimeError('Device command capacity reached')
        cid = uid()
        future = asyncio.get_running_loop().create_future()
        conn.pending[cid] = future
        self.db.record('device.command', 'sent', request_id=cid, details={'device_id': device_id, 'tool': command.tool})
        try:
            await conn.send({'type': 'command', 'command_id': cid, **command.model_dump()})
            result = await asyncio.wait_for(future, timeout)
            self.db.record('device.command_result', 'ok' if result['ok'] else 'failed', request_id=cid,
                           details={'device_id': device_id, 'tool': command.tool, 'output_chars':len(result.get('output','')), 'output_sha256':hashlib.sha256(result.get('output','').encode()).hexdigest(), 'ok':result['ok']})
            return {**result, 'command_id': cid}
        except TimeoutError:
            self.db.record('device.command_result', 'timeout', request_id=cid, details={'device_id': device_id})
            raise
        except asyncio.CancelledError:
            self.db.record('device.command_result', 'cancelled', request_id=cid, details={'device_id': device_id})
            raise
        except Exception:
            self.db.record('device.command_result', 'failed', request_id=cid, details={'device_id': device_id})
            raise
        finally:
            conn.pending.pop(cid, None)
            if not future.done():
                future.cancel()
