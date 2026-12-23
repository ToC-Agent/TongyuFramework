import re
from tongyu_desktop.api import BrainError
from tongyu_desktop.connection import BRAIN_ORIGIN
from tongyu_desktop.workspace import WorkspaceStore
from tongyu_desktop.project_tools import ProjectTools
from tongyu_desktop.project_client import ClientRun
from tongyu_desktop import fileops609
from tongyu_desktop.feishu_cli import verified_identity,Feishu
runs={}
def dispatch(api,m,p):
    if m=='studio':
        url=p['path']; verb=p.get('verb','GET')
        if not re.fullmatch(r'/api/(agents|workbench/capabilities|tasks(?:[?]limit=100|/[a-f0-9]{32}(?:/cancel)?)|v060/(?:skills|models|workflows|connectors|connector-jobs|workflow-retry|model-config)(?:/[a-zA-Z0-9_.-]+){0,2})',url) or '..' in url or verb not in ('GET','POST','DELETE','PUT'): raise BrainError('不支持的管理操作')
        return api._request(verb,url,**({'json':p['data']} if 'data' in p else {}))
    if m=='lake':return api._request('GET','/api/lake611/status')
    if m=='retry':return api._request('POST','/api/lake611/retry')
    if m=='memory':return api.memory660(p['action'],p)
    if m=='context':return api.context660(p['id'])
    if m=='context_save':return api.save_context660(p['id'],p['value'])
    if m=='expert':return api.put_agent(p['id'],p['name'],p['prompt'],p.get('enabled',True))
    if m=='export_trace':return api.export_activity674(p['id'],p['path'])
    if m=='export_data':return api.export_data(p['path'])
    store=WorkspaceStore(api.identity['account_id'],BRAIN_ORIGIN)
    if m=='folder':return store.add(p['path'])
    if m=='groups':return store.groups
    if m=='workspace_state':return {'groups':store.groups,'history':store.history}
    if m=='group_create':return store.create(p['name'])
    if m=='group_rename':return store.rename(p['id'],p['name'])
    if m=='group_bind':
        kind=p['kind'];rid=p['id'];gid=p.get('group_id')
        if kind=='session':api.history(rid)
        elif kind=='task':api.task(rid)
        else:raise BrainError('无效记录类型')
        if gid:
            if not store.get(gid):raise BrainError('分组不存在')
            store.bind(gid,kind,rid,p.get('title',''))
        else:store.unbind(kind,rid)
        return {'groups':store.groups,'history':store.history}
    if m=='remove':store.remove(p['id']);return True
    if m=='project':
        group=store.get(p['group']) if p.get('group') else None
        if group and not group.get('root'):raise BrainError('逻辑分组不关联文件夹，请选择实际目录')
        if not group and not p.get('feishu'):raise BrainError('请选择工作区')
        tool=ProjectTools(group,[],p.get('edit',False),Feishu(verified_identity(),NativeGate()) if p.get('feishu') else None)
        run=ClientRun(api,tool);tid=run.start(p['instruction'],{});runs[tid]=run;return tid
    run=runs.get(p.get('id'))
    if not run:raise BrainError('工作区任务已失效')
    t=run.tools
    if m=='tick':
        task=run.tick()
        if task['status']=='succeeded':
            task['changes']=[{'id':k,'preview':s.path+'\n'+s.text} for k,s in t.stages.items()]+[{'id':k,'preview':op.preview} for k,op in t.operations.items()]
        return task
    if m=='commit':
        key=p['key']
        if api.task(run.tid)['status']!='succeeded':raise BrainError('任务尚未成功')
        backup=store.directory/'backups'
        return str(fileops609.apply(t,key,backup) if key in t.operations else t.apply(key,backup))
    raise BrainError('未知请求')

class NativeGate:
    def __init__(self):
        import threading
        self.closed=threading.Event()
    def approve(self,title,detail):
        import json,sys,secrets
        nonce=secrets.token_hex(16)
        print(json.dumps(dict(approval=nonce,title=title,detail=detail)),flush=True)
        reply=json.loads(sys.stdin.readline())
        if reply.get('nonce')!=nonce or reply.get('approved') is not True:
            raise BrainError('飞书操作已拒绝。')
