"""Owner C: explicitly approved, one-shot workspace read + device transport.

Not an OS sandbox. No arbitrary shell, writes, recursive scan or background
remote control. Never trust model-generated paths or commands as permission.
"""
import json
import os
import stat
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .api import BrainError, _id

MAX_BYTES = 65536
ALLOWED_SUFFIXES = {'.txt', '.md', '.csv', '.json', '.log', '.py', '.yaml', '.yml', '.xml', '.ini', '.toml'}


def _plain_path(path):
    """Fail closed on links, junctions, reparse points and special files."""
    p = Path(os.path.abspath(path))
    if os.name == 'nt' and (p.anchor.startswith('\\\\') or not p.drive or ':' in str(p)[2:]):
        raise BrainError('仅支持本地磁盘普通文件，不支持 UNC 或备用数据流。')
    for part in reversed((p, *p.parents)):
        info = part.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
            raise BrainError('拒绝符号链接、目录联接和重解析点。')
    return p


class ApprovedRead:
    """Only the exact text file explicitly selected by the current user."""
    def __init__(self, path):
        try:
            self.file = _plain_path(path)
            info = self.file.stat()
        except OSError:
            raise BrainError('文件不存在或不可访问。') from None
        if not stat.S_ISREG(info.st_mode) or self.file.suffix.lower() not in ALLOWED_SUFFIXES:
            raise BrainError('只允许普通 UTF-8 文本文件。')
        if info.st_size > MAX_BYTES:
            raise BrainError('文件超过 64 KiB 联调上限。')
        if (self.file.name.endswith((' ', '.')) or ':' in self.file.name or '\\' in self.file.name
                or len(self.file.name) > 512):
            raise BrainError('不支持该文件名。')
        self.workspace_id = uuid.uuid4().hex
        self.used = False

    @property
    def command(self):
        return {'tool': 'workspace.read_text', 'workspace_id': self.workspace_id,
                'path': self.file.name}

    def read(self):
        # Recheck immediately before read; the user must not change the path while
        # the test runs. Windows race-free handle confinement is a later feature.
        try:
            file = _plain_path(self.file)
            flags = os.O_RDONLY | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0)
            fd = os.open(file, flags)
            with os.fdopen(fd, 'rb') as f:
                info = os.fstat(f.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_BYTES:
                    raise BrainError('拒绝非普通文件或超限文件。')
                data = f.read(MAX_BYTES + 1)
            if len(data) > MAX_BYTES:
                raise BrainError('文件超过 64 KiB 联调上限。')
            return data.decode('utf-8-sig')
        except (OSError, UnicodeError):
            raise BrainError('无法读取 UTF-8 文本文件。') from None

    def execute(self, event):
        cid = _id(event.get('command_id'))
        result = {'type': 'result', 'command_id': cid, 'ok': False, 'output': '', 'error': ''}
        if (self.used or event.get('type') != 'command'
                or set(event) != {'type', 'command_id', 'tool', 'workspace_id', 'path'}
                or any(event.get(k) != v for k, v in self.command.items())):
            return {**result, 'error': 'Command not explicitly approved'}
        self.used = True
        try:
            return {**result, 'ok': True, 'output': self.read()}
        except BrainError as exc:
            return {**result, 'error': str(exc)}


def run_device_check(api, path):
    """Caller must obtain explicit user approval to upload this file first.

    Register a temporary device, check its hello, send exactly one approved
    command via Brain HTTP -> WebSocket -> local executor -> HTTP response,
    then revoke the temporary device. Never store device tokens locally.
    """
    approved = ApprovedRead(path)
    if getattr(api, 'is_demo', False):
        result = approved.execute({'type': 'command', 'command_id': uuid.uuid4().hex, **approved.command})
        if not result['ok']:
            raise BrainError(result['error'])
        return {'mode': 'demo', 'ok': True, 'output': result['output'], 'device_id': None, 'revoked': None}
    from websockets.sync.client import connect
    device = api.register_device('Tongyu Desktop one-shot check')
    did = _id(device['device_id'])
    revoke_warning = ''
    failure = None
    response = None
    try:
        aid = _id(api.identity['account_id'])
        expected = f'/ws/users/{aid}/devices/{did}'
        if device.get('ws_path') != expected or device.get('protocol') != 1:
            raise BrainError('设备协议或归属异常。')
        token = device.get('device_token')
        if not isinstance(token, str) or not token:
            raise BrainError('设备令牌缺失。')
        with connect(api.websocket_origin + expected, additional_headers={'Authorization': 'Bearer ' + token},
                     proxy=None, open_timeout=10, close_timeout=3, max_size=128*1024) as ws:
            hello = json.loads(ws.recv(timeout=10))
            if hello != {'type': 'hello', 'device_id': did, 'protocol': 1}:
                raise BrainError('设备握手异常。')
            with ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(api.dispatch_device, did, approved.command)
                command = json.loads(ws.recv(timeout=15))
                result = approved.execute(command)
                ws.send(json.dumps(result, ensure_ascii=False))
                received = future.result(timeout=45)
                if any(received.get(k) != v for k, v in result.items()):
                    raise BrainError('设备返回结果不一致。')
                if not result['ok']:
                    raise BrainError(result['error'])
                response = {'mode': 'live', 'ok': True, 'output': result['output'], 'device_id': did}
    except BrainError as exc:
        failure = str(exc)
    except Exception as exc:
        failure = f'设备联调失败 ({type(exc).__name__})，请在 Studio 检查设备。'
    finally:
        try:
            if api.revoke_device(did).get('revoked') is not True:
                raise BrainError('Device revoke not confirmed')
        except Exception:
            # Do not hide a cleanup failure; the server token may still exist.
            revoke_warning = '临时设备撤销未确认，请在 Studio 撤销该设备：' + did
    if failure is not None:
        raise BrainError(failure + ('；' + revoke_warning if revoke_warning else ''))
    return {**response, 'revoked': not revoke_warning, 'warning': revoke_warning}
