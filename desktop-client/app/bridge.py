"""Private child process; no TCP listener and no credentials on command line."""
import json
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "desktop"))
from tongyu_desktop.api import BrainAPI, BrainError
from tongyu_desktop.connection import BRAIN_ORIGIN
from tongyu_desktop.executor import ApprovedRead, run_device_check

import extra
import metrics
from tongyu_desktop.documents076 import Documents, context_message
from tongyu_desktop.ui_perf682 import DeltaBatch
api = None
def send(obj):
    print(json.dumps(obj, ensure_ascii=True), flush=True)

def dispatch(method, params, rid):
    global api
    if method == 'health':
        with_api = BrainAPI(BRAIN_ORIGIN)
        try: return with_api.health()
        finally: with_api.close()
    if method in ('login', 'register'):
        if api is not None: raise BrainError('请先退出当前账号。')
        client = BrainAPI(BRAIN_ORIGIN)
        try:
            client.health()
            if method == 'register':
                return client.register(params['username'], params['password'])
            identity = client.login(params['username'], params['password'])
            api = client
            return {'username': identity['username'], 'account_id': identity['account_id']}
        finally:
            if api is not client: client.close()
    if api is None: raise BrainError('请先登录。')
    if method == 'logout':
        extra.runs.clear()
        try: api.logout()
        finally:
            api.close()
            api = None
        return True
    if method in ('documents076','import_documents076','delete_document076','memory076'):
        store=Documents(api.identity['account_id'])
        if method=='documents076':return store.state()
        if method=='import_documents076':return store.import_many(params['paths'])
        if method=='delete_document076':return store.delete(params['id'])
        return store.memory(params['enabled'])
    def selected():
        return Documents(api.identity['account_id']).selected(params.get('documents076',[]),params.get('message',params.get('instruction','')))
    def recall_enabled():
        return Documents(api.identity['account_id']).state()['memory']
    if method == 'stream':
        batch=DeltaBatch(lambda text:send({'id':rid,'event':'delta','text':text}),interval=.05)
        first=True
        def emit(text):
            nonlocal first
            batch.add(text)
            if first:batch.flush();first=False
        def progress(text):
            batch.flush()
            send({'id':rid,'event':'progress','text':text})
        try:
            files=selected()
            web=bool(params.get('web'))
            if files and web:raise BrainError('为保护本地资料，普通对话请关闭联网搜索后发送；协作任务可独立启用公开研究。')
            recall=''
            if recall_enabled() and not web:
                recall=api._request('POST','/api/workbench/recall076',json={'query':params['message'][:20000],'session_id':params['sid']})['context']
            msg=context_message(params['message'],files,recall)
            result=api.stream(params['sid'],msg,emit,progress,
                effort=params.get('effort') or None,web_research=web,
                lake_plain=params.get('plain') is True and not files and not recall)
            result['turn_metrics']=metrics.turn_metrics(result.get('usage'))
            return result
        finally:batch.flush()
    if method == 'device_read':
        return run_device_check(api, params['path'])
    if method == 'read_attachment':
        p = ApprovedRead(params['path'])
        return {'name':p.file.name,'text':p.read()}
    calls = {
        'session_metrics': lambda:metrics.session_metrics(api,params['id']),
        'sessions': lambda:api.sessions(), 'history':lambda:api.history(params['id']),
        'new_session':lambda:api.create_session(params['title']),
        'tasks': lambda:api.tasks(), 'task': lambda:api.task_with_followup075(params['id']),
        'followup_task':lambda:api.followup075(params['id'],params['message'],params['request_id'],selected(),recall_enabled(),params.get('web_research',True),params.get('execution_mode'),*([True] if params.get('web_force') else [])),
        'new_task': lambda:api.create_job(params['instruction'], employee_id=params.get('employee_id') or None,skill_id=params.get('skill_id') or None,team_id=params.get('team_id') or None,max_parallel_agents=params.get('max_parallel_agents'),max_retries=params.get('max_retries'),files076=selected(),recall076=recall_enabled(),web_research=params.get('web_research',True),execution_mode=params.get('execution_mode'),**({'web_force':True} if params.get('web_force') else {})),
        'cancel_task': lambda:api.cancel_task(params['id']),
        'pause_task':lambda:api.pause660(params['id']),
        'resume_task':lambda:api.resume660(params['id'],params.get('answer')),
        'agents':lambda:api.agents(), 'capabilities':lambda:api.capabilities(),
        'schedules':lambda:api.schedules(),
        'new_schedule':lambda:api.create_schedule(params['instruction'],params['delay_seconds']),
        'cancel_schedule':lambda:api.cancel_schedule(params['id']),
        'notes':lambda:api.notes(params.get('q','')), 'new_note':lambda:api.add_note(params['title'],params['content']),
        'note':lambda:api.note(params['id']),
        'memories':lambda:api.memories660(),
        'delete_history':lambda:api.delete_history(params['kind'],params['id']),
    }
    if method in ('studio','lake','retry','memory','expert','folder','groups','workspace_state','group_create','group_rename','group_bind','remove','project','tick','commit','export_trace','export_data','context','context_save'):return extra.dispatch(api,method,params)
    if method not in calls: raise BrainError('不支持的调用。')
    return calls[method]()

def main():
    for line in sys.stdin:
        rid = None
        try:
            request = json.loads(line)
            rid = request['id']
            if not isinstance(rid,str): raise ValueError()
            result=dispatch(request['method'],request.get('params',{}),rid)
            send({'id':rid,'ok':True,'result':result})
        except BrainError as e:
            send({'id':rid,'ok':False,'error':str(e)})
        except Exception as e:
            send({'id':rid,'ok':False,'error':'操作失败：'+type(e).__name__+'。请刷新状态，不自动重试。'})
    if api is not None:
        api.close()

if __name__=='__main__': main()
