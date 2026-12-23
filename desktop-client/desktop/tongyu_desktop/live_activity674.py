"""Bounded display projection; never mutates server events or report data."""
from .activity608 import render_activity
from .task_presentation660 import display_result

LIVE_EVENTS=64
LIVE_CHARS=20000
RESULT_CHARS=2400


def _clip(value,n):
    if not isinstance(value,str) or len(value)<=n:return value
    return value[:max(0,n-40)]+"\n[本地预览省略，完整内容仍保存在云端]"


def _matches(e,step,tab,all_agents):
    if not all_agents and step and ((e.get('details') or {}).get('step_id')!=step.get('id') or e.get('agent_id')!=step.get('agent_id')):return False
    k=e.get('kind','')
    if tab=='run':return k not in ('activity.model.reasoning','activity.model.output')
    if tab=='think':return k in ('activity.model.thinking','activity.model.reasoning','activity.model.generating','activity.model.stream','model.failed','model.call')
    if tab=='output':return k in ('activity.model.output','activity.model.generating','model.failed','model.call')
    return True


def _event_preview(event):
    e={**event};d=dict(event.get('details') or {})
    e['details']=d
    if 'text' in e:e['text']=_clip(e['text'],800)
    for k,v in list(d.items()):
        if isinstance(v,str):d[k]=_clip(v,400)
        elif k=='documents' and isinstance(v,list):
            d[k]=[{a:_clip(b,180) for a,b in row.items()} for row in v[:3] if isinstance(row,dict)]
    return e


def _step_preview(step):
    return {**step,**{k:_clip(step[k],RESULT_CHARS if k=='result' else 500) for k in ('result','error','instruction') if k in step}}


def live_activity(task,step,tab,all_agents,names):
    """Return bounded Markdown, visible count, and an honest older-record flag.

    Select after filtering, so one busy agent cannot erase another agent's
    visible slice. Only cached recent events are inspected (bounded by API).
    """
    a=task.get('activity608');events=(a or {}).get('items',[])
    visible=[e for e in events if _matches(e,step,tab,all_agents)]
    previews=[_event_preview(e) for e in visible[-LIVE_EVENTS:]]
    selected=[_step_preview(s) for s in task.get('steps',[]) if all_agents or not step or s.get('id')==step.get('id')]
    selected_step=_step_preview(step) if step else None
    base={**task,'steps':selected}
    older=bool((a or {}).get('older_available')) or len(visible)>len(previews)
    note='\n\n> 实时轻量预览：仅显示近期事件及节点成果摘要；完整事件记录请使用「导出轨迹」。'
    while True:
        view={**base,'activity608':{**a,'items':previews}} if isinstance(a,dict) else base
        text=render_activity(view,selected_step,tab,all_agents,names)
        if len(text)+len(note)<=LIVE_CHARS or not previews:break
        # Shrink in chunks, never repeatedly re-render a huge growing history.
        previews=previews[max(1,len(previews)//3):];older=True
    if len(text)+len(note)>LIVE_CHARS:
        text=_clip(text,LIVE_CHARS-len(note));older=True
    return text+note,len(previews),older


def live_result(task):
    if task.get('status') not in ('queued','planning','running'):return display_result(task)
    # Only active-stage previews are bounded. Terminal reports and exports stay full.
    steps=[{**s,'result':_clip(s.get('result'),RESULT_CHARS)} for s in task.get('steps',[])]
    return display_result({**task,'steps':steps})


def view_signature(task,step_id,tab,all_agents,follow):
    a=task.get('activity608') or {}
    steps=task.get('steps',[])
    chosen=steps if all_agents or step_id is None else [s for s in steps if s.get('id')==step_id]
    return (task.get('task_id'),task.get('status'),step_id,tab,all_agents,follow,
            a.get('next_after_id'),len(a.get('items',[])),a.get('has_more'),a.get('error'),a.get('older_available'),
            tuple((s.get('id'),s.get('status'),s.get('result'),s.get('error'),s.get('instruction')) for s in chosen))
