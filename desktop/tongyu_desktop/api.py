"""Account-scoped Brain v0.5 API client, independent of GUI."""
import json
import re
from urllib.parse import urlparse

import httpx


class BrainError(RuntimeError):
    pass


_ID = re.compile(r'^[a-f0-9]{32}$')


def _id(value):
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise BrainError('Invalid server resource ID')
    return value


class BrainAPI:
    def __init__(self, base_url, transport=None):
        u = urlparse(base_url)
        if not ((u.scheme == 'http' and u.hostname == '127.0.0.1') or (u.scheme == 'https' and u.hostname)) or u.username or u.password or u.path not in ('', '/') or u.query or u.fragment:
            raise BrainError('Brain requires verified HTTPS or a trusted local loopback tunnel')
        self.http = httpx.Client(base_url=base_url, trust_env=False, follow_redirects=False,
                                 timeout=httpx.Timeout(150, connect=10), transport=transport)
        self.token = ''
        self.identity = None

    def close(self):
        self.http.close()
        self.token = ''
        self.identity = None

    def _headers(self):
        return {'Authorization': f'Bearer {self.token}'} if self.token else {}

    @staticmethod
    def _check(response):
        if response.is_success:
            return
        message = {401: '登录失败或登录已失效，请重新登录。', 404: '资源不存在或不属于当前账号。',
                   429: '请求过多，请稍后再试。', 403: '无权修改公共专家，请复制为私人专家。', 409: '用户名已占用或操作状态冲突。', 422: '请求参数无效。'}.get(response.status_code, '云端请求失败。')
        raise BrainError(f'{message} HTTP {response.status_code}')

    def _request(self, method, path, **kwargs):
        try:
            r = self.http.request(method, path, headers=self._headers(), **kwargs)
            self._check(r)
            return r.json()
        except httpx.HTTPError as exc:
            raise BrainError(f'连接云端失败 ({type(exc).__name__})。检查连接后重试，不自动重复提交。') from None

    def health(self):
        result = self._request('GET', '/api/health')
        if result.get('service') != 'Tongyu Brain' or result.get('authentication') != 'account_password' or result.get('status') != 'online':
            raise BrainError('目标不是已验收的 Tongyu Brain 账号版服务。')
        return result

    def _verify_identity(self, username):
        identity = self._request('GET', '/api/auth/me')
        _id(identity.get('account_id'))
        if identity.get('username', '').casefold() != username.casefold():
            raise BrainError('登录账号不匹配。')
        self.identity = identity
        return identity

    def register(self, username, password):
        return self._request('POST','/api/auth/register',json={'username':username,'password':password})

    def agents(self):
        return self._request('GET','/api/agents')['items']

    def put_agent(self, agent_id, name, prompt, enabled=True):
        if not re.fullmatch(r'[a-zA-Z0-9_-]{1,64}',agent_id):
            raise BrainError('Invalid employee ID')
        return self._request('PUT','/api/agents/'+agent_id,json={'name':name,'prompt':prompt,'enabled':enabled})

    def capabilities(self):
        return self._request('GET','/api/workbench/capabilities')

    def create_job(self,instruction,employee_id=None,skill_id=None,library_query=None,team_id=None):
        return _id(self._request('POST','/api/workbench/jobs',json={'instruction':instruction,'employee_id':employee_id,'skill_id':skill_id,'library_query':library_query,'team_id':team_id})['task_id'])

    def schedules(self):
        return self._request('GET','/api/workbench/schedules')['items']

    def create_schedule(self,instruction,delay_seconds,employee_id=None,skill_id=None,team_id=None):
        return self._request('POST','/api/workbench/schedules',json={'instruction':instruction,'delay_seconds':delay_seconds,'employee_id':employee_id,'skill_id':skill_id,'team_id':team_id})

    def cancel_schedule(self,sid):
        return self._request('DELETE','/api/workbench/schedules/'+_id(sid))

    def notes(self,q=''):
        return self._request('GET','/api/workbench/library',params={'q':q})['items']

    def add_note(self,title,content):
        return self._request('POST','/api/workbench/library',json={'title':title,'content':content})

    def note(self,nid):
        return self._request('GET','/api/workbench/library/'+_id(nid))

    def export_data(self,path):
        # File written only on a complete validated stream; never overwrite on failure.
        import os, tempfile
        from pathlib import Path
        dest=Path(path)
        temp=None
        count=0
        try:
            with self.http.stream('GET','/api/workbench/export',headers=self._headers()) as response:
                self._check(response)
                if not response.headers.get('content-type','').startswith('application/x-ndjson'):
                    raise BrainError('Invalid export type')
                with tempfile.NamedTemporaryFile(mode='w',encoding='utf-8',newline='\n',dir=dest.parent,delete=False) as f:
                    temp=Path(f.name)
                    for line in response.iter_lines():
                        row=json.loads(line)
                        if row.get('account_id') != self.identity['account_id']:
                            raise BrainError('Export account mismatch')
                        f.write(json.dumps(row,ensure_ascii=False)+'\n'); count+=1
                os.replace(temp,dest)
            return count
        finally:
            if temp is not None: temp.unlink(missing_ok=True)

    def login(self, username, password):
        self.token = ''
        self.identity = None
        result = self._request('POST', '/api/auth/login', json={'username': username, 'password': password})
        self.token = result['access_token']
        try:
            return self._verify_identity(username)
        except BaseException:
            self.token = ''
            raise

    def resume(self, username, token):
        self.token = token
        self.identity = None
        try:
            return self._verify_identity(username)
        except BaseException:
            self.token = ''
            raise

    def logout(self):
        try:
            if self.token:
                self._request('POST', '/api/auth/logout')
        finally:
            self.token = ''
            self.identity = None

    def sessions(self):
        return self._request('GET', '/api/sessions')['items']

    def create_session(self, title):
        return _id(self._request('POST', '/api/sessions', json={'title': title[:200]})['session_id'])

    def history(self, session_id):
        return self._request('GET', '/api/sessions/' + _id(session_id))

    def stream(self, session_id, message, emit):
        _id(session_id)
        if not 1 <= len(message) <= 20000:
            raise BrainError('消息长度须为 1–20000 字符。')
        request_id = None
        parts = []
        usage = {}
        done = None
        try:
            with self.http.stream('POST', '/api/chat/stream', headers=self._headers(),
                                  json={'session_id': session_id, 'message': message}) as response:
                self._check(response)
                if not response.headers.get('content-type', '').startswith('text/event-stream'):
                    raise BrainError('服务端没有返回 SSE。')
                for line in response.iter_lines():
                    if not line.startswith('data:'):
                        continue
                    event = json.loads(line[5:].strip())
                    kind = event.get('type')
                    if event.get('session_id') != session_id:
                        raise BrainError('会话事件身份不一致。')
                    rid = _id(event.get('request_id'))
                    if request_id is None:
                        if kind == 'error':
                            raise BrainError('云端生成失败，未收到完成事件。')
                        if kind != 'start':
                            raise BrainError('缺少流式开始事件。')
                        request_id = rid
                    elif request_id != rid or done is not None or kind == 'start':
                        raise BrainError('流式事件顺序或请求身份异常。')
                    if kind == 'delta':
                        text = event['text']
                        if not isinstance(text, str):
                            raise BrainError('无效增量文本。')
                        parts.append(text)
                        emit(text)
                    elif kind == 'usage':
                        usage = event['usage']
                    elif kind == 'error':
                        raise BrainError('云端生成失败，当前回答不完整。')
                    elif kind == 'done':
                        done = event
        except httpx.HTTPError as exc:
            raise BrainError(f'流式连接中断 ({type(exc).__name__})，请查看云端历史确认保存状态。') from None
        except (ValueError, KeyError, TypeError):
            raise BrainError('云端流式数据格式异常。') from None
        if done is None:
            raise BrainError('未收到完成事件，请刷新历史确认是否保存。')
        return {**done, 'answer': ''.join(parts), 'usage': usage,
                'complete': done.get('finish_reason') == 'stop' and done.get('history_saved') is True and bool(''.join(parts).strip())}

    # Stable cloud task and device APIs shared by the four feature modules.
    def create_task(self, instruction):
        if not 1 <= len(instruction) <= 20000 or not instruction.strip():
            raise BrainError('任务描述须为 1–20000 字符。')
        return _id(self._request('POST', '/api/tasks', json={'instruction': instruction})['task_id'])

    def task(self, task_id):
        result = self._request('GET', '/api/tasks/' + _id(task_id))
        if result.get('task_id') != task_id:
            raise BrainError('任务身份不一致。')
        return result

    def tasks(self):
        return self._request('GET', '/api/tasks')['items']

    def cancel_task(self, task_id):
        return self._request('POST', '/api/tasks/' + _id(task_id) + '/cancel')

    def register_device(self, name):
        return self._request('POST', '/api/devices', json={'name': name})

    def revoke_device(self, device_id):
        return self._request('DELETE', '/api/devices/' + _id(device_id))

    def dispatch_device(self, device_id, command):
        return self._request('POST', '/api/devices/' + _id(device_id) + '/dispatch',
                             json=command, timeout=httpx.Timeout(40, connect=10))

    @property
    def websocket_origin(self):
        return str(self.http.base_url).rstrip('/').replace('https://','wss://',1).replace('http://','ws://',1)
