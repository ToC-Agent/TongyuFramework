"""Unified, account-scoped recent history. Never manufacture a chat from a job."""
from datetime import datetime, timezone
from .api import _id, BrainError
from .workflow import ACTIVE, TERMINAL


def title_for(value):
    text=str(value or '')
    for marker in ('\n\n[Tongyu local workspace]','\n\n[Selected skill]'):
        text=text.split(marker,1)[0]
    return ' '.join(text.split())[:100]


def stamp():return datetime.now(timezone.utc).isoformat(timespec='milliseconds')


class RecentHistory:
    def __init__(self):self.sessions={};self.tasks={}
    def clear(self):self.sessions.clear();self.tasks.clear()
    def set_sessions(self,items):
        self.sessions={_id(r['id']):{**r,'kind':'session','title':title_for(r.get('title')) or '未命名会话'} for r in items}
    def set_tasks(self,items):
        # Refresh can overlap a more recent poll; keep newer state for matching IDs.
        old=self.tasks;self.tasks={}
        for row in items:
            rid=_id(row['id']);previous=old.get(rid,{})
            if previous:self.tasks[rid]=previous
            self.upsert_task(row)
    def upsert_task(self,row,source=None,title=None):
        rid=_id(row.get('task_id') or row['id']);old=self.tasks.get(rid,{})
        status=row.get('status',old.get('status','queued'))
        updated=row.get('updated_at') or old.get('updated_at') or stamp()
        stale=bool(old.get('_server_updated_at') and row.get('updated_at') and old['_server_updated_at']>row['updated_at'])
        if old.get('status') in TERMINAL and status in ACTIVE:
            stale=not bool(row.get('updated_at') and old.get('_server_updated_at') and row['updated_at']>old['_server_updated_at'])
        data={**old,'id':rid,'kind':'task','status':old['status'] if stale else status,
              'title':title_for(title or row.get('title') or row.get('instruction') or old.get('title')) or '协作任务 '+rid[:8],
              'source':source or row.get('source') or old.get('source') or 'task',
              'updated_at':old.get('updated_at',updated) if stale else updated,
              '_server_updated_at':old.get('_server_updated_at') if stale else row.get('updated_at') or old.get('_server_updated_at'),
              'created_at':row.get('created_at') or old.get('created_at') or updated}
        self.tasks[rid]=data;return data
    def get(self,kind,rid):return (self.sessions if kind=='session' else self.tasks).get(rid)
    def remove(self,kind,rid):
        if kind not in ('session','task'):raise BrainError('未知记录类型。')
        (self.sessions if kind=='session' else self.tasks).pop(rid,None)
    def rows(self):
        return sorted([*self.sessions.values(),*self.tasks.values()],key=lambda r:(r.get('kind')=='task' and r.get('status') in ACTIVE,r.get('updated_at') or r.get('created_at') or '',r['id']),reverse=True)
