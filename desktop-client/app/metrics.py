"""Read-only, account-scoped metrics. Count recorded actions, not hidden reasoning."""
from tongyu_desktop.api import _id, BrainError

def count(v):
    return v if type(v) is int and v >= 0 else None

def first_count(*values):
    return next((x for v in values if (x:=count(v)) is not None),None)

def usage_fields(u):
    if not isinstance(u,dict):u={}
    # OpenAI/Qwen/DeepSeek: prompt_tokens already includes reads and writes.
    # Native Anthropic: input_tokens is uncached; add the separately reported cache tokens.
    inp=first_count(u.get('prompt_tokens'),u.get('promptTokenCount'))
    native_read=count(u.get('cache_read_input_tokens'))
    native_write=count(u.get('cache_creation_input_tokens'))
    if inp is None:
        inp=count(u.get('input_tokens'))
        if inp is not None and (native_read is not None or native_write is not None):
            inp+= (native_read or 0)+(native_write or 0)
    details=[u.get(k) for k in ('prompt_tokens_details','input_tokens_details')]
    cached=first_count(*(d.get('cached_tokens') for d in details if isinstance(d,dict)),
        u.get('prompt_cache_hit_tokens'),u.get('cached_tokens'),native_read,u.get('cachedContentTokenCount'))
    if inp is None and cached is not None:
        miss=count(u.get('prompt_cache_miss_tokens'))
        if miss is not None:inp=cached+miss
    out=first_count(u.get('completion_tokens'),u.get('output_tokens'),u.get('candidatesTokenCount'))
    total=first_count(u.get('total_tokens'),u.get('totalTokenCount'))
    if total is None and inp is not None and out is not None:total=inp+out
    if inp is None or cached is not None and cached>inp:cached=None
    return inp,out,total,cached

def turn_metrics(usage):
    inp,out,total,cached=usage_fields(usage)
    return dict(prompt_tokens=inp,completion_tokens=out,total_tokens=total,cached_tokens=cached,
                cache_hit_rate=round(100*cached/inp,1) if cached is not None and inp else None,
                cache_status='unreported' if cached is None else 'zero_input' if not inp else 'miss' if cached==0 else 'hit')

def summarise(rows, rounds, complete=True):
    completed={}
    web=set()
    for e in rows:
        rid=e.get('request_id')
        if not rid:continue
        if e.get('kind')=='chat.completed':completed[rid]=e.get('details') or {}
        elif e.get('kind')=='web.completed':web.add(rid)
    vals=[(usage_fields(d.get('usage')),d) for d in completed.values()]
    def sum_known(index):
        known=[u[index] for u,d in vals if u[index] is not None]
        return sum(known) if known else None
    cache_pairs=[(u[0],u[3]) for u,d in vals if u[0] is not None and u[3] is not None]
    denominator=sum(i for i,c in cache_pairs)
    speed=[(u[1],d.get('latency_ms')) for u,d in vals if u[1] is not None and type(d.get('latency_ms')) in (int,float) and d['latency_ms']>0]
    return {'rounds':rounds,'recorded_steps':len(completed)+len(web),'completed_requests':len(completed),'web_steps':len(web),
        'total_tokens':sum_known(2),'prompt_tokens':sum_known(0),'completion_tokens':sum_known(1),
        'usage_covered':sum(u[2] is not None for u,d in vals),'cache_covered':len(cache_pairs),'cache_input_tokens':denominator if cache_pairs else None,
        'cached_tokens':sum(c for i,c in cache_pairs) if cache_pairs else None,
        'cache_hit_rate':round(100*sum(c for i,c in cache_pairs)/denominator,1) if denominator else None,
        'avg_output_tps':round(1000*sum(n for n,t in speed)/sum(t for n,t in speed),1) if speed else None,
        'speed_covered':len(speed),'trace_complete':complete,
        'models':list(dict.fromkeys(str(d.get('model')) for d in completed.values() if d.get('model')))}

def session_metrics(api,sid):
    sid=_id(sid)
    detail=api.history(sid)
    rounds=sum(isinstance(m,dict) and m.get('role')=='user' for m in detail.get('messages',[]))
    rows=[];complete=True
    for kind in ('chat.completed','web.completed'):
        cursor=0
        for _ in range(20):
            d=api._request('GET','/api/traces',params={'session_id':sid,'kind':kind,'after_id':cursor,'limit':1000})
            page=d.get('items',[])
            if not isinstance(page,list):raise BrainError('轨迹格式异常')
            rows.extend(page)
            if len(page)<1000:break
            next_cursor=d.get('next_after_id')
            if type(next_cursor) is not int or next_cursor<=cursor:raise BrainError('轨迹分页异常')
            cursor=next_cursor
        else:complete=False
    return summarise(rows,rounds,complete)
