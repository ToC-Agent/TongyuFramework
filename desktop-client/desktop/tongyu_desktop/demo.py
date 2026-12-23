"""Developer-only offline demonstration. No server, no account or model claims."""
import uuid
from .api import BrainError


def uid():
    return uuid.uuid4().hex


class DemoAPI:
    is_demo = True

    def __init__(self):
        self.identity = {'account_id': uid(), 'username': 'offline-demo'}
        self._sessions = {}
        self._tasks = {}

    def close(self):
        self._sessions.clear(); self._tasks.clear()

    def logout(self):
        self.close()

    def health(self):
        return {'service': 'Tongyu Offline Demo', 'version': 'demo', 'status': 'demo', 'model': 'OFFLINE MOCK'}

    def sessions(self):
        return [{'id': sid, 'title': item['title']} for sid, item in self._sessions.items()]

    def create_session(self, title):
        sid = uid(); self._sessions[sid] = {'title': title, 'messages': []}; return sid

    def history(self, sid):
        item = self._sessions[sid]
        return {'session_id': sid, 'title': item['title'], 'messages': [m.copy() for m in item['messages']], 'turns': len(item['messages']) // 2}

    def stream(self, sid, message, emit, progress=None, effort=None, lake_plain=False):
        prior = self._sessions[sid]['messages']
        answer = '【离线模拟，不调用 Qwen】收到：' + message
        if prior:
            answer += '\n上一轮用户消息：' + prior[-2]['content']
        for text in [answer[:12], answer[12:]]:
            emit(text)
        prior.extend([{'role': 'user', 'content': message}, {'role': 'assistant', 'content': answer}])
        return {'complete': True, 'history_saved': True, 'finish_reason': 'stop', 'usage': {}, 'latency_ms': 0, 'answer': answer}

    def create_task(self, instruction):
        if not instruction.strip() or len(instruction)>20000:
            raise BrainError('任务描述不能为空或超长。')
        tid = uid()
        self._tasks[tid] = {'task_id': tid, 'id': tid, 'instruction': instruction, 'status': 'queued', 'steps': [], 'result': None, 'error': None}
        return tid

    def task(self, task_id):
        task = self._tasks[task_id]
        if task['status'] == 'queued':
            task.update(status='running', steps=[{'id':'s1','agent_id':'planner','status':'running'}])
        elif task['status'] == 'running':
            task.update(status='succeeded', steps=[{'id':'s1','agent_id':'planner','status':'succeeded'},{'id':'s2','agent_id':'reviewer','status':'succeeded'}], result='【离线模拟】任务生命周期演示完成，未调用真实模型。')
        return {**task, 'steps': [s.copy() for s in task['steps']]}

    def tasks(self):
        return [dict(id=t['id'], status=t['status'],title=t['instruction'][:100]) for t in reversed(list(self._tasks.values()))]

    def delete_history(self,kind,rid):
        data=self._sessions if kind=='session' else self._tasks if kind=='task' else {}
        if rid not in data:raise BrainError('记录不存在。')
        if kind=='task' and data[rid]['status'] in ('queued','planning','running'):raise BrainError('请先取消任务。')
        del data[rid];return {'deleted':True,kind+'_id':rid}

    def cancel_task(self, task_id):
        task = self._tasks[task_id]
        if task['status'] in {'queued','running'}:
            task['status'] = 'cancelled'
        return {'task_id': task_id, 'status': task['status'], 'cancelled': task['status']=='cancelled'}

    def agents(self):
        return [{'id':'general','name':'离线助理','prompt':'仅用于界面演示','enabled':True}]

    def capabilities(self):
        return {'skills':[], 'connectors':[]}

    def schedules(self):
        return []

    def notes(self,q=''):
        return []

    def _dev_only(self,*a,**k):
        raise BrainError('此功能请使用本地开发服务（dev_server.bat / dev.bat），而非内存演示。')

    put_agent = create_job = create_schedule = cancel_schedule = add_note = note = export_data = _dev_only
