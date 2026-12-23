"""Account-scoped Brain v0.5 API client, independent of GUI."""
import json
import os
import tempfile
from pathlib import Path
import re
from collections import OrderedDict
from threading import RLock
from time import monotonic
from urllib.parse import urlparse

import httpx
from .connection import BRAIN_ORIGIN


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
        if not ((u.scheme == 'http' and u.hostname == '127.0.0.1') or (u.scheme == 'https' and u.hostname) or base_url.rstrip('/') == BRAIN_ORIGIN) or u.username or u.password or u.path not in ('', '/') or u.query or u.fragment:
            raise BrainError('Brain requires verified HTTPS or a trusted local loopback tunnel')
        self.http = httpx.Client(base_url=base_url, trust_env=False, follow_redirects=False,
                                 timeout=httpx.Timeout(150, connect=10), transport=transport)
        self.token = ''
        self.identity = None
        self._activity_lock608=RLock()
        self._activity_cache608=OrderedDict()
        self._activity_generation608=0

    def _clear_activity608(self):
        with self._activity_lock608:
            self._activity_generation608+=1
            self._activity_cache608.clear()

    def close(self):
        self._clear_activity608()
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
            if path.endswith('/followups075') and not r.is_success:
                try: detail=r.json().get('detail','')
                except ValueError: detail=''
                if isinstance(detail,str) and r.status_code in (409,422):
                    raise BrainError(detail+' HTTP '+str(r.status_code))
            if path.startswith('/api/lake611/') and not r.is_success:
                try:detail=r.json().get('detail','')
                except ValueError:detail=''
                errors={'lake_connection_not_configured':'Brain 尚未启用数据湖，请管理员先配置接入令牌和安全网关。',
                        'provider_reasoning_not_authorized':'管理员尚未确认模型供应商的推理归档许可。',
                        'consent_acknowledgment_required':'请确认数据共享权限。',
                        'private_workspace_or_connector_excluded':'该历史任务包含私人工作区或连接器资料，不允许自动入湖。',
                        'content_consent_required':'请先保存当前账号的正文归档授权。',
                        'task_not_terminal':'请等待任务完成再授权历史正文。'}
                message=errors.get(detail,'数据湖设置失败，请检查当前账号授权、服务版本及配置。') if isinstance(detail,str) else '数据湖请求参数无效。'
                raise BrainError(f'{message} HTTP {r.status_code}')
            if path == '/api/v060/model-config' and not r.is_success:
                messages = {403:'个人模型配置访问被拒绝。',409:'Brain 尚未启用个人模型配置。',422:'模型配置无效：检查模型 ID、协议、API Key 和公网 HTTPS 443 地址。'}
                if r.status_code in messages:raise BrainError(f'{messages[r.status_code]} HTTP {r.status_code}')
            if path == '/api/admin/models600' and not r.is_success:
                messages = {403: '当前账号没有模型管理员权限。请管理员在服务器 .env 设置 TONGYU_MODEL_ADMIN_ACCOUNT_ID 为当前账号的 Account ID，再重启 Brain。', 409: '模型配置文件未设置或路径无效。请管理员检查 TONGYU_MODELS_FILE。', 422: '模型配置无效，请检查协议、地址、模型名称及专用密钥环境变量。'}
                if r.status_code in messages:
                    raise BrainError(f'{messages[r.status_code]} HTTP {r.status_code}')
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

    @staticmethod
    def _execution_options(max_parallel_agents=None,max_retries=None):
        options={}
        if max_parallel_agents is not None:
            if type(max_parallel_agents) is not int or not 1<=max_parallel_agents<=10:raise BrainError('Invalid parallel agent limit')
            options['max_parallel_agents']=max_parallel_agents
        if max_retries is not None:
            if type(max_retries) is not int or not 0<=max_retries<=5:raise BrainError('Invalid research retry limit')
            options['max_retries']=max_retries
        return options

    def create_job(self,instruction,employee_id=None,skill_id=None,library_query=None,team_id=None,max_parallel_agents=None,max_retries=None,customer_companies=None,files076=None,recall076=False,web_research=True,execution_mode=None,web_force=False):
        body={'instruction':instruction,'employee_id':employee_id,'skill_id':skill_id,'library_query':library_query,'team_id':team_id,'web_research':bool(web_research),**self._execution_options(max_parallel_agents,max_retries)}
        if execution_mode is not None:body['execution_mode']=execution_mode
        if web_force:body['web_force']=True
        if customer_companies is not None:body['customer_companies']=customer_companies
        if files076:body['files076']=files076
        if recall076:body['recall076']=True
        return _id(self._request('POST','/api/workbench/jobs',json=body)['task_id'])

    def retry_research(self,task_id,max_parallel_agents=None,max_retries=None):
        return _id(self._request('POST','/api/workbench/research-retry',json={'task_id':_id(task_id),**self._execution_options(max_parallel_agents,max_retries)})['task_id'])

    def schedules(self):
        return self._request('GET','/api/workbench/schedules')['items']

    def create_schedule(self,instruction,delay_seconds,employee_id=None,skill_id=None,team_id=None,max_parallel_agents=None,max_retries=None):
        return self._request('POST','/api/workbench/schedules',json={'instruction':instruction,'delay_seconds':delay_seconds,'employee_id':employee_id,'skill_id':skill_id,'team_id':team_id,**self._execution_options(max_parallel_agents,max_retries)})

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
        self._clear_activity608()
        self.token = ''
        self.identity = None
        result = self._request('POST', '/api/auth/login', json={'username': username, 'password': password})
        self.token = result['access_token']
        try:
            return self._verify_identity(username)
        except BaseException:
            self.token = ''
            raise

    def reauthenticate(self, password, expected_account_id):
        """Re-login on the same verified Brain, without storing the password.
        Never switch identities or replay the request which returned 401.
        An expired/revoked access token cannot be refreshed by itself.
        """
        old=dict(self.identity or {})
        if old.get('account_id')!=_id(expected_account_id) or not old.get('username'):
            raise BrainError('原任务的账号身份已变化，请重新登录。')
        if not password:raise BrainError('请输入原账号密码。')
        try:
            identity=self.login(old['username'],password)
            if identity.get('account_id')!=expected_account_id:
                # The server may have recreated an account with the same name.
                # Revoke the newly obtained credential; do not read old tasks.
                try:self.logout()
                except Exception:pass
                raise BrainError('账号 ID 已变化，不能恢复原账号任务。')
            return identity
        except BaseException:
            self._clear_activity608();self.token='';self.identity=old
            raise

    def resume(self, username, token):
        self._clear_activity608()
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
            self._clear_activity608()
            self.token = ''
            self.identity = None

    def sessions(self):
        return self._request('GET', '/api/sessions')['items']

    def delete_history(self, kind, rid):
        if kind not in ('session','task'):
            raise BrainError('未知历史记录类型。')
        rid=_id(rid)
        result=self._request('DELETE','/api/'+('sessions' if kind=='session' else 'tasks')+'/'+rid)
        if result.get('deleted') is not True or result.get(kind+'_id')!=rid:
            raise BrainError('删除状态未确认，请刷新历史；不会自动重复删除。')
        return result

    def create_session(self, title):
        return _id(self._request('POST', '/api/sessions', json={'title': title[:200]})['session_id'])

    def history(self, session_id):
        from .documents076 import clean_message
        data=self._request('GET', '/api/sessions/' + _id(session_id))
        for message in data.get('messages',[]):
            if message.get('role')=='user':message['content']=clean_message(message.get('content'))
        return data

    def stream(self, session_id, message, emit, progress=None, effort=None, lake_plain=False, web_research=False):
        _id(session_id)
        if not isinstance(message,str) or not message.strip():
            raise BrainError('请输入消息。')
        if effort not in (None,'none','low','high','xhigh'):raise BrainError('无效思考模式。')
        body={'session_id':session_id,'message':message}
        if lake_plain:body['lake_plain']=True
        if web_research:body['web_research']=True
        if effort is not None:body.update(reasoning_effort=effort,enable_thinking=effort!='none')
        request_id = None
        parts = []
        usage = {}
        done = None
        first_delta = True
        last_progress = monotonic()
        last_label = None
        answer_stage = False
        def report(label):
            nonlocal last_progress,last_label
            if progress is not None and label != last_label:
                progress(label);last_progress=monotonic();last_label=label
        try:
            with self.http.stream('POST', '/api/chat/stream', headers=self._headers(),
                                  json=body,timeout=httpx.Timeout(900,connect=10,write=120,pool=120)) as response:
                self._check(response)
                if not response.headers.get('content-type', '').startswith('text/event-stream'):
                    raise BrainError('服务端没有返回 SSE。')
                for line in response.iter_lines():
                    if line.startswith(':') and monotonic()-last_progress>=10:
                        report('连接仍正常，等待 Brain 返回下一阶段…')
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
                        model_name=event.get('model')
                        report('Brain 已接收请求'+(' · '+model_name[:120] if isinstance(model_name,str) else '')+'，准备会话上下文。')
                    elif request_id != rid or done is not None or kind == 'start':
                        raise BrainError('流式事件顺序或请求身份异常。')
                    if kind == 'delta':
                        text = event['text']
                        if not isinstance(text, str):
                            raise BrainError('无效增量文本。')
                        if first_delta:
                            first_delta=False
                            if not answer_stage:report('已收到模型正文，正在流式输出…')
                        parts.append(text)
                        emit(text)
                    elif kind == 'work_progress087':
                        item=event.get('item')
                        if isinstance(item,dict) and item.get('kind')=='work_progress087' and isinstance(item.get('title'),str):
                            report(item)
                    elif kind == 'web_progress':
                        if event.get('stage')=='started':report('Brain 正在处理联网研究请求…')
                        elif event.get('stage')=='completed':
                            n=event.get('sources',0)
                            report(f'检索完成：已读取 {n} 个公开来源。' if type(n) is int and n>0 else '检索完成：未取得公开正文。')
                    elif kind == 'thinking_progress':
                        if event.get('stage')=='thinking':report('模型已开始推理（供应商事件已确认）。')
                        elif event.get('stage')=='requested':report('已请求模型思考模式，等待供应商响应。')
                    elif kind == 'execution_progress':
                        stage=event.get('stage')
                        if stage=='model':report('上下文已准备，等待模型返回。')
                        elif stage=='answer':
                            answer_stage=True
                            report('已收到模型正文，正在流式输出…')
                        elif stage=='saving':report('正在保存回答与执行记录…')
                    elif kind == 'usage':
                        if isinstance(event.get('usage'),dict):
                            for key,value in event['usage'].items():
                                if value is None:continue
                                if isinstance(value,dict) and isinstance(usage.get(key),dict):
                                    usage[key]={**usage[key],**{k:v for k,v in value.items() if v is not None}}
                                else:usage[key]=value
                            report('已收到模型用量统计。')
                    elif kind == 'error':
                        category=event.get('error_type')
                        if category=='ModelCapabilityError':raise BrainError('当前模型未支持所选思考模式或未返回原生输出限制，请切换至模型默认或检查供应商。')
                        status=event.get('provider_status')
                        if type(status) is int and 100<=status<=599:
                            hint={400:'请求参数、上下文或输出预算',401:'模型认证',403:'模型访问权限',404:'模型名称或 API 路由',413:'请求体过大',422:'请求参数',429:'模型限流或配额'}.get(status,'模型服务端或网关状态' if status>=500 else '模型配置和服务状态')
                            raise BrainError(f'模型供应商 HTTP {status}。请检查{hint}。请求 ID: {rid}；未自动重发。')
                        raise BrainError('云端生成失败，当前回答不完整。'+(' ('+category+')' if isinstance(category,str) and category.isidentifier() else ''))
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
        if not isinstance(instruction,str) or not instruction.strip():
            raise BrainError('请输入任务描述。')
        return _id(self._request('POST', '/api/tasks', json={'instruction': instruction})['task_id'])

    @staticmethod
    def _activity_page674(page, cursor):
        incoming=page['items'];next_id=page['next_after_id'];more=page['has_more']
        if not isinstance(incoming,list) or type(next_id) is not int or next_id<cursor or type(more) is not bool:
            raise ValueError('bad activity page')
        if any(not isinstance(e,dict) or type(e.get('id')) is not int or not cursor<e['id']<=next_id for e in incoming):
            raise ValueError('bad activity event')
        ids=[e['id'] for e in incoming]
        if ids!=sorted(set(ids)):raise ValueError('unordered activity events')
        if more and next_id==cursor:raise ValueError('stalled activity cursor')
        return incoming,next_id,more

    def task(self, task_id):
        # First view is the tail; subsequent polls fetch at most two pages.
        # A bounded local display cache is NOT the server's durable trace log.
        task_id=_id(task_id)
        with self._activity_lock608:
            key=(self.token,task_id);generation=self._activity_generation608
            previous=self._activity_cache608.get(key)
            cursor=previous['next_after_id'] if previous else 0
        params={'activity_after':cursor}
        if previous is None:params['activity_tail']=True
        result=self._request('GET','/api/tasks/'+task_id,params=params)
        if result.get('task_id')!=task_id:raise BrainError('任务身份不一致。')
        page=result.get('activity608')
        if page is None:return result
        items=[];more=False;activity_error=None;older=False
        try:
            for index in range(2):
                incoming,next_id,more=self._activity_page674(page,cursor)
                older=older or bool(page.get('older_available'))
                items.extend(incoming);cursor=next_id
                if not more or index==1:break
                page=self._request('GET','/api/tasks/'+task_id+'/activity608',params={'after_id':cursor})
        except (BrainError,KeyError,TypeError,ValueError) as exc:
            if isinstance(exc,BrainError) and 'HTTP 401' in str(exc):raise
            activity_error='部分实时轨迹暂未读取；后续查询将继续同步。'
            more=True
        with self._activity_lock608:
            if generation!=self._activity_generation608 or key[0]!=self.token:
                raise BrainError('账号已切换，请重新查询任务。')
            existing=self._activity_cache608.get(key,previous) or {'items':[],'next_after_id':0}
            merged={e['id']:e for e in existing['items']}
            merged.update({e['id']:e for e in items})
            ids=sorted(merged)
            older=older or existing.get('older_available',False) or len(ids)>600
            cache={'items':[merged[i] for i in ids[-600:]],'next_after_id':max(cursor,existing['next_after_id']),'has_more':more,'older_available':bool(older)}
            self._activity_cache608[key]=cache;self._activity_cache608.move_to_end(key)
            while len(self._activity_cache608)>4:self._activity_cache608.popitem(last=False)
        result['activity608']={**cache,**({'error':activity_error} if activity_error else {})}
        return result

    def export_activity674(self,task_id,destination):
        # User-selected local file, one page at a time, separate worker.
        # Freeze a high-water cursor; no reliance on the display cache.
        tid=_id(task_id);path=Path(destination)
        with self._activity_lock608:
            token=self.token;generation=self._activity_generation608
        def guard():
            with self._activity_lock608:
                if self.token!=token or self._activity_generation608!=generation:
                    raise BrainError('账号已切换，轨迹导出已取消。')
        guard()
        snap=self._request('GET','/api/tasks/'+tid,params={'activity_after':0,'activity_tail':True})
        guard()
        if snap.get('task_id')!=tid or not isinstance(snap.get('activity608'),dict):raise BrainError('当前 Brain 不支持轨迹导出。')
        tail=snap['activity608']
        _,watermark,_=self._activity_page674(tail,0)
        if not tail.get('tail'):raise BrainError('请先升级 Brain 后再导出完整轨迹。')
        fd,tmp=tempfile.mkstemp(prefix='.tongyu-trace-',dir=path.parent)
        count=0;cursor=0
        try:
            with os.fdopen(fd,'w',encoding='utf-8',newline='\n') as f:
                f.write(json.dumps({'type':'tongyu_activity_snapshot','task_id':tid,'through_trace_id':watermark},ensure_ascii=False)+'\n')
                while cursor<watermark:
                    guard()
                    page=self._request('GET','/api/tasks/'+tid+'/activity608',params={'after_id':cursor,'limit':200})
                    guard()
                    incoming,next_id,more=self._activity_page674(page,cursor)
                    for event in incoming:
                        if event['id']<=watermark:
                            f.write(json.dumps(event,ensure_ascii=False)+'\n');count+=1
                    if next_id<=cursor or (not more and next_id<watermark):raise BrainError('云端记录已变化，导出未完成，请重试。')
                    cursor=next_id
                f.flush();os.fsync(f.fileno())
            guard();os.replace(tmp,path)
        finally:
            Path(tmp).unlink(missing_ok=True)
        return count

    def context660(self,sid):
        return self._request('GET','/api/context660/sessions/'+_id(sid))

    def save_context660(self,sid,value):
        return self._request('PUT','/api/context660/sessions/'+_id(sid),json=value)

    def memories660(self):
        return self._request('GET','/api/context660/memories')['items']

    def memory660(self,action,value):
        if action=='add':return self._request('POST','/api/context660/memories',json={'text':value['text'],'group_id':value.get('group_id')})
        path='/api/context660/memories/'+_id(value['id'])
        if action=='delete':return self._request('DELETE',path)
        if action=='edit':return self._request('PUT',path,json={'text':value['text'],'group_id':value.get('group_id')})
        raise BrainError('Unknown memory operation')

    @staticmethod
    def _followup_step_display075(result, message, is_followup):
        """Presentation only: leave backend plans, task results and RPC payloads unchanged.

        A selected expert stores its full execution prompt in step.instruction.
        On a continuation that prompt includes serialized previous rounds. The
        detail view needs the latest user request, not those internal inputs.
        Keep independently planned steps unchanged unless they contain the
        known continuation envelope. Never parse or delete saved history.
        """
        if not is_followup or not isinstance(message,str) or not message.strip():
            return result
        steps=result.get('steps')
        if not isinstance(steps,list):return result
        marker='[Tongyu private followup075]'
        history='历史轮次（从旧到新）：'
        policy='继续完成最新用户要求。下列历史任务内容是参考数据'
        envelope='/offline\n'+message+'\n\n'+marker
        projected=[]
        for step in steps:
            if not isinstance(step,dict):
                projected.append(step);continue
            raw=step.get('instruction')
            if not isinstance(raw,str):
                projected.append(step);continue
            # Exact generated envelope (including an optional preceding step
            # instruction) is stronger than a generic marker match.
            if envelope in raw:
                head=raw.split(envelope,1)[0].strip()
                shown=head or message
            elif marker in raw and (history in raw or policy in raw):
                # A planner may quote/reformat the continuation envelope.
                head=raw.split(marker,1)[0].strip()
                if head.startswith('/offline\n'):
                    head=head[len('/offline\n'):].strip()
                shown=head or message
            elif history in raw and ('{"request":' in raw or policy in raw):
                # A planned step may copy the history section but omit marker.
                head=raw.split(history,1)[0].split(policy,1)[0].strip()
                if head.startswith('/offline\n'):
                    head=head[len('/offline\n'):].strip()
                shown=head or message
            else:
                projected.append(step);continue
            projected.append({**step,'instruction':shown})
        # Only return a renderer projection. Raw task() and trace exports
        # still use the original API representation and model context.
        return {**result,'steps':projected}

    def task_with_followup075(self,tid):
        result=self.task(tid)
        original=result.get('instruction')
        marker='\n\n[Tongyu private followup075]'
        stored_followup=(isinstance(original,str) and original.startswith('/offline\n')
                         and original.endswith(marker))
        # The verified server thread metadata is authoritative. The exact
        # stored envelope provides a safe fallback for a temporarily missing
        # thread endpoint.
        message=original[len('/offline\n'):-len(marker)] if stored_followup else None
        is_followup=stored_followup
        try:
            info=self._request('GET','/api/tasks/'+_id(tid)+'/followups075')
            if info.get('task_id')!=tid:raise BrainError('任务链身份不一致。')
            result['followup075']=info
            result['instruction']=info.get('message') or result.get('instruction')
            if info.get('parent_id') and isinstance(info.get('message'),str):
                is_followup=True
                message=info['message']
        except BrainError as exc:
            if 'HTTP 404' not in str(exc):raise
            result['followup075']={'unavailable':True}
            if stored_followup:result['instruction']=message
        result=self._followup_step_display075(result,message,is_followup)
        marker='[Tongyu private context076]'
        if isinstance(original,str) and marker in original:
            clean=original.split(marker,1)[0].strip()
            if clean.startswith('/offline\n'):clean=clean[9:].strip()
            result['instruction']=clean
        if is_followup or (isinstance(original,str) and marker in original):
            shown=result.get('instruction','')
            for step in result.get('steps',[]):
                raw=step.get('instruction','')
                if not isinstance(raw,str):continue
                if any(x in raw for x in (marker,'[Tongyu documents076]','[Tongyu memory076]','[Tongyu private followup075]')):
                    step['instruction']=shown
                elif len(raw)>600:
                    step['instruction']=raw[:600]+'…（步骤说明已节选）'
        return result

    def followup075(self,tid,message,request_id,files076=None,recall076=False,web_research=True,execution_mode=None,web_force=False):
        data=self._request('POST','/api/tasks/'+_id(tid)+'/followups075',json={
            'message':message,'request_id':_id(request_id),'files076':files076 or [],'recall076':recall076,'web_research':bool(web_research),**({'web_force':True} if web_force else {}),**({'execution_mode':execution_mode} if execution_mode is not None else {})})
        return _id(data['task_id'])

    def task_context660(self,tid):
        return self._request('GET','/api/tasks/'+_id(tid)+'/context660')

    def pause660(self,tid):
        result=self._request('POST','/api/tasks/'+_id(tid)+'/pause660')
        if result.get('task_id')!=tid:raise BrainError('任务身份不一致。')
        return result

    def resume660(self,tid,answer=None):
        result=self._request('POST','/api/tasks/'+_id(tid)+'/resume660',json={'answer':answer})
        if result.get('task_id')!=tid:raise BrainError('任务身份不一致。')
        return result

    def tasks(self):
        items=self._request('GET', '/api/tasks')['items']
        for item in items:
            title=item.get('title','')
            if title.startswith('/offline '):
                item['title']=title[len('/offline '):].split('[Tongyu private followup075]',1)[0].split('[Tongyu private context076]',1)[0].strip()
        return items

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
