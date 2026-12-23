"""Authenticated local tool client over existing HTTPS (no reverse port)."""
import re
import httpx
from .api import BrainError,_id
from .workflow import ACTIVE,Workflow

def request(api,method,path,lease=None,**kwargs):
    headers=api._headers()
    if lease:headers['X-Tongyu-Lease']=lease
    try:
        r=api.http.request(method,path,headers=headers,timeout=httpx.Timeout(30,connect=10),**kwargs)
        if r.status_code==404 and path=='/api/workbench/harness':raise BrainError('Brain 尚未安装 V0.5.8 Harness 补丁。请先升级服务器。')
        api._check(r);return r.json()
    except httpx.HTTPError as exc:raise BrainError('Harness HTTPS 请求中断：'+type(exc).__name__+'；请检查任务状态，不自动重复提交。') from None


class ClientRun:
    def __init__(self,api,tools):self.api=api;self.tools=tools;self.tid=None;self.lease=None
    def start(self,text,options):
        caps=request(self.api,'GET','/api/workbench/harness')
        if caps.get('protocol')!=1:raise BrainError('Brain Harness 协议不兼容。')
        payload={'instruction':text,**options,'workspace':self.tools.root is not None,'edit':self.tools.edit,'feishu':self.tools.feishu is not None}
        if self.tools.root is not None and caps.get('workspace609')==1:payload['workspace609']=True
        if payload.get('public_query') and caps.get('workspace609')!=1:raise BrainError('请先升级 Brain 到 RC6.3 再使用联合研究。')
        if self.tools.feishu is not None and caps.get('feishu_extension')==1:
            from .feishu_capabilities import OPERATIONS,WRITE_TOOLS
            writable=getattr(self.tools.feishu,'write_enabled',False)
            payload['feishu_write']=writable
            payload['feishu_tools']=[k for k in caps.get('tools',[]) if k in ('feishu.search','feishu.fetch','feishu.agenda') or k in OPERATIONS and (writable or k not in WRITE_TOOLS)]
        elif self.tools.feishu is not None and getattr(self.tools.feishu,'write_enabled',False):raise BrainError('请先升级 Brain 再启用飞书写入。')
        r=request(self.api,'POST','/api/workbench/harness',json=payload)
        self.tid=_id(r['task_id']);lease=r.get('lease')
        if r.get('protocol')!=1 or not isinstance(lease,str) or not re.fullmatch(r'[A-Za-z0-9_-]{30,128}',lease):raise BrainError('工具租约协议异常。请查看任务历史。')
        self.lease=lease;return self.tid
    def tick(self):
        task=self.api.task(self.tid)
        if task['status'] not in ACTIVE:return task
        try:pending=request(self.api,'GET',f'/api/workbench/harness/{self.tid}/next',self.lease)
        except BrainError:
            task=self.api.task(self.tid)
            if task['status'] not in ACTIVE:return task
            raise
        command=pending.get('command')
        if command is not None:
            result=self.tools.execute(command)
            try:
                response=request(self.api,'POST',f'/api/workbench/harness/{self.tid}/result',self.lease,json=result)
                if response.get('accepted') is not True:raise BrainError('工具结果未确认。')
            except BrainError:
                task=self.api.task(self.tid)
                if task['status'] not in ACTIVE:return task
                raise
        return self.api.task(self.tid)

