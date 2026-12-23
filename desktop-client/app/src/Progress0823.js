// Same component for source builds and the existing offline Electron runtime.
export function makeProgress0823(React) {
  const h=React.createElement
  const css='.ty23{font:inherit;display:grid;gap:8px;min-width:0;margin:17px 0 20px;padding:15px 0 3px;border-top:1px solid var(--line);overflow-wrap:anywhere}.ty23 .head23{display:flex;align-items:center;gap:9px;font-size:15px;line-height:1.55;font-weight:540}.ty23 .signal23{display:inline-block;flex:none;width:15px;height:15px;border:2px solid var(--accent,#25a69a);border-right-color:transparent;border-radius:50%;animation:tyspin23 1.25s linear infinite}.ty23 .finish23{font-weight:600;color:#28b18e;font-size:17px}.ty23 .issue23{color:#d79939}.ty23 .elapsed23{margin-left:3px;white-space:nowrap;font-variant-numeric:tabular-nums;font-size:12px;color:var(--muted);font-weight:400}.ty23 .meta23,.ty23 .note23,.ty23 .tools23{padding-left:24px;line-height:1.65;font-size:13px}.ty23 .meta23,.ty23 .tools23{color:var(--muted)}.ty23 .tools23{display:flex;gap:6px 17px;flex-wrap:wrap}.ty23 details{max-width:100%;margin:0;padding:0;border:none}.ty23 details[open]{flex-basis:100%}.ty23 summary{display:list-item;cursor:pointer;font-size:13px;color:var(--muted);width:fit-content;line-height:1.7}.ty23 summary:hover{color:var(--accent)}.ty23 ol{margin:7px 0 1px 5px;padding:0 0 0 15px;border-left:1px solid var(--line);list-style:none}.ty23 li{margin:6px 0;line-height:1.6;color:inherit;overflow-wrap:anywhere}.ty23 .draft23{white-space:pre-wrap;padding:7px 0 0 24px;font-size:14px;line-height:1.8}.ty23 code{user-select:text;display:block;color:var(--muted);font-size:12px;white-space:pre-wrap;overflow-wrap:anywhere}.ty23 .step23{margin-left:8px;color:var(--muted)}.ty23.chat23{border:0;margin:4px 0 15px;padding:0}.page:has(.ty23.task23)>.page-title>div{display:none}.page:has(.ty23.task23)>.page-title{justify-content:flex-end;margin-bottom:6px}.page:has(.ty23.task23) .surface[hidden]{display:none}.page:has(.ty23.task23) .task-actions{flex-wrap:wrap}.ty-diag23>summary{cursor:pointer;font-size:13px;color:var(--muted)}@keyframes tyspin23{to{transform:rotate(1turn)}}@media(prefers-reduced-motion:reduce){.ty23 .signal23{animation:none}}'
  const stages={
    planning:'正在整理任务要求',reviewing:'正在核对已有结果',searching:'正在检索公开资料',
    parallel:'正在同步检索和分析',specialists:'专家正在处理分工',evidence:'已收到检索结果',
    writing:'正在整理报告',continuing:'正在续写报告',adjusting:'正在调整执行方案',
    repairing:'正在修正报告',delivered:'已生成结果',partial:'已保留阶段成果',clarify:'需要补充信息',
    resuming:'正在读取上次的工作进度'
  }
  const states={succeeded:'已完成',incomplete:'部分完成',failed:'执行中断',awaiting_input:'需要补充信息',paused:'已暂停',interrupted:'已中断',cancelled:'已取消',queued:'等待调度',running:'执行中',planning:'正在规划'}
  const reason={search_forecast:'剩余检索预算可能不够下一次请求，正在用已有资料写报告。',search_cost:'检索已达到预算，正在整理可核实的结论。',unmetered:'检索用量回执不完整，已停止补查并整理现有结果。',checkpoint:'沿用上次的资料，直接整理报告。',same_gap:'重复的检索已跳过，正在整理现有资料。',no_new_material:'继续检索没有新增来源，正在整理已有发现。',use_material:'已有可用材料，正在整理结论与待核实项。',search_limit:'本轮检索已结束，正在汇总资料。',time_reserve:'已为报告预留时间，正在汇总已有结果。',token_reserve:'已预留本轮 Token 用于汇总。',call_reserve:'正在用本轮最后一次调用整理结果。'}
  const heading='\n\n---\n**引用来源（本轮实际取得）**\n'
  const clean=v=>String(v||'').replace(/https?:\/\/[^\s]+/gi,'').replace(/\s+/g,' ').trim().slice(0,240)
  const safe=v=>typeof v==='string'&&!/(?:<\s*\/?\s*(think|reasoning|analysis)\b|"action"\s*:|(?:^|\s)(?:web_extractor_call|resource_or_recovery_limit)\b)/i.test(v)
  function refs(t){
    const raw=String(t.result||''),idx=raw.lastIndexOf(heading)
    if(idx<0&&t.error==='resource_or_recovery_limit'){
      const legacy=raw.split('\n\n**已取得的来源**\n')
      if(legacy.length===2){
        const lines=legacy[1].trim().split('\n')
        const list=lines.map(v=>v.match(/^- \[(S\d+)\] ()(https?:\/\/\S+?)（.*）$/)).filter(Boolean)
        if(list.length&&list.length===lines.length){
          const body=legacy[0].replace(/^> 执行预算或恢复上限已达到。[^\n]*\n+/,'').trim()
          return {list,body:body==='尚未取得可交付的完整结果。'?'':body}
        }
      }
    }
    const list=idx<0?[]:raw.slice(idx+heading.length).split('\n').map(line=>line.match(/^- \[(S\d+)\] (.*?) · (https?:\/\/\S+?)（(.*)）$/)).filter(Boolean)
    return {list,body:list.length&&list.length===raw.slice(idx+heading.length).trimEnd().split('\n').length?raw.slice(0,idx):raw}
  }
  const answer=t=>refs(t).body
  function sources(t){
    const rows=new Map()
    function add(url,title,id){
      try{
        const u=new URL(url)
        if(!['http:','https:'].includes(u.protocol)||u.username||u.password)return
        const prev=rows.get(url)||{url,host:u.hostname.replace(/^www\./,''),ids:[]}
        if(id&&!prev.ids.includes(id))prev.ids.push(id)
        prev.name=prev.name||clean(title)||prev.host
        rows.set(url,prev)
      }catch{}
    }
    refs(t).list.forEach(m=>add(m[3],m[2],m[1]))
    for(const item of t.followup075?.web078?.sources||[])add(item.url,item.title)
    return Array.from(rows.values())
  }
  function links(rows){
    if(!rows.length)return null
    return h('details',null,h('summary',null,'查看来源 · '+rows.length),h('ol',null,rows.map(v=>h('li',{key:v.url},
      h('details',null,h('summary',null,v.ids.map(id=>'['+id+'] ').join('')+v.name+(v.name===v.host?'':' · '+v.host)),h('code',null,v.url))))))
  }
  function elapsed(ms){
    const s=Math.max(0,Math.floor(ms/1000))
    return (s>=60?Math.floor(s/60)+' 分 ':'')+(s%60)+' 秒'
  }
  function Clock({running,base,at}){
    const [now,set]=React.useState(Date.now)
    React.useEffect(()=>{if(!running)return;const token=setInterval(()=>set(Date.now()),1000);return ()=>clearInterval(token)},[running])
    if(!Number.isFinite(base)&&!Number.isFinite(at))return null
    return h('span',{className:'elapsed23'},elapsed((base||0)+(running&&Number.isFinite(at)?Math.max(0,now-at):0)))
  }
  function lead(running,text,warning,base,at){
    return h('div',{className:'head23'},h('span',{className:running?'signal23':'finish23'+(warning?' issue23':''),'aria-hidden':true},running?'':warning?'◷':'✓'),
      h('span',{role:'status'},text),h(Clock,{running,base,at}))
  }
  function history(lines){
    const selected=lines.filter((s,i)=>s&&s!==lines[i-1]).slice(-12)
    if(!selected.length)return null
    return h('details',null,h('summary',null,'查看进展'),h('ol',null,selected.map((line,i)=>h('li',{key:i},line))))
  }
  function draft(items){
    const start=items.findLast(v=>v.kind==='activity.model.stream'&&v.details?.call_id&&!v.details.step_id)
    if(!start)return ''
    const raw=items.filter(v=>v.kind==='activity.model.output'&&v.id>start.id&&v.details?.call_id===start.details.call_id&&v.details?.provider_call===start.details.provider_call).map(v=>v.text||'').join('').trimStart()
    if(!/^(FINAL|PARTIAL)\r?\n/.test(raw)||!safe(raw))return ''
    return raw.replace(/^(FINAL|PARTIAL)\r?\n/,'').replace(/https?:\/\/\S+/g,'').slice(-550)
  }
  const resumeLabel=t=>t.error==='resource_or_recovery_limit'&&sources(t).length?'用已有资料生成报告':'继续任务'
  function Task({task:t,error}){
    const items=t.activity608?.items||[], events=items.filter(e=>e.kind==='plan.progress0823')
    const last=t.progress0823||events.at(-1),p=last?.details||{},web=t.followup075?.web078||{},rows=sources(t)
    const steps=t.steps||[],done=steps.filter(x=>x.status==='succeeded').length
    const running=['queued','running','planning'].includes(t.status),ok=t.status==='succeeded'
    const limited=t.error==='resource_or_recovery_limit'
    const count=p.sources?? Math.max(Number(web.source_count)||0,rows.length)
    const text=running&&t.status!=='queued'&&(!p.stage||['writing','reviewing','planning','continuing','repairing'].includes(p.stage))?draft(items):''
    let title=states[t.status]||'任务状态已更新'
    if(running&&t.status!=='queued')title=text?'正在生成回答':stages[p.stage]||(web.status==='running'?'正在检索公开资料':title)
    if(!running&&limited)title='报告尚未完成'
    const note=running?(p.stage==='writing'&&reason[p.reason]||''):limited?
      ('上次执行达到资源或重试上限。'+(count&&(t.followup075?.recovery||t.recovery660)?.can_resume?'继续时会先用已保存的资料生成报告。':'')):
      error&&safe(error)?clean(error):''
    const webLabel=web.request?.enabled===false?'联网关闭':web.request?.enabled===true?(web.request.force?'已开启主动联网':'按需联网'):''
    const fmt=n=>n.toLocaleString('zh-CN')
    const meta=[webLabel,p.reused&&'从上次进度继续',p.search_calls>0&&'检索 '+p.search_calls+' 次',count>0&&'已取得 '+count+' 个来源',
      p.model_tokens>0&&'本次模型 '+fmt(p.model_tokens)+' Token',
      p.search_tokens>0&&'累计检索 '+fmt(p.search_tokens)+' Token',
      p.unknown_searches>0&&'检索用量回执不全',p.missing_model>0&&'模型用量回执不全',
      p.errors>0&&p.errors+' 次未取得材料',steps.length>0&&'专家任务 '+done+' / '+steps.length,
      running&&steps.some(s=>s.status==='running')&&steps.filter(s=>s.status==='running').length+' 项执行中'].filter(Boolean)
    const lines=[]
    for(const e of events){
      const a=e.details||{},s=stages[a.stage]
      if(!s)continue
      const entry=a.stage==='evidence'?'已汇总 '+(a.sources||0)+' 个来源':s.replace(/^正在/,'')
      if(lines.at(-1)!==entry)lines.push(entry)
      if(a.stage==='writing'&&reason[a.reason])lines.push(reason[a.reason].replace(/正在/g,'已'))
    }
    const queries=[...new Set(items.filter(v=>v.kind?.includes('search')&&safe(v.details?.query)).map(v=>clean(v.details.query)).filter(Boolean))]
    for(const q of queries.slice(-4))lines.push('检索「'+q+'」')
    for(const step of steps.slice(-6))lines.push((states[step.status]||'已记录')+' · '+clean(step.instruction||step.agent_id))
    const tail=[web.providers?.join('、'),web.search_hits_max>0&&'单次最多命中 '+web.search_hits_max+' 条'].filter(Boolean).join(' · ')
    if(tail)lines.push(tail)
    return h('section',{className:'ty23 task23','aria-label':'任务进展'},
      h('style',null,css),lead(running,title,!ok,p.latency_ms,typeof p.latency_ms==='number'?Date.parse(last?.timestamp):NaN),
      meta.length?h('div',{className:'meta23'},meta.join(' · ')):null,
      note?h('div',{className:'note23'},note):null,
      text?h('div',{className:'draft23'},text):null,
      h('div',{className:'tools23'},history(lines),links(rows)))
  }
  function Chat({items,active,answerStarted,finishReason}){
    const lines=items.map(x=>[x.text,x.work?.detail].filter(v=>safe(v)&&clean(v)).map(clean).join(' · ')).filter(Boolean)
    const rows=sources({followup075:{web078:{sources:items.flatMap(x=>x.work?.sources||[])}}})
    if(!lines.length&&!rows.length&&!active)return null
    const fail=!!finishReason&&finishReason!=='stop'
    const first=items.find(x=>Number.isFinite(x.at))?.at
    const total=!active&&Number.isFinite(first)&&Number.isFinite(items.at(-1)?.at)?items.at(-1).at-first:undefined
    return h('section',{className:'ty23 chat23','aria-label':'回答进展'},h('style',null,css),
      lead(active,active?(answerStarted?'正在回答':(lines.at(-1)||'正在处理问题')):fail?'回答已中断':'已完成',fail,total,active?first:NaN),
      h('div',{className:'tools23'},history(lines),links(rows)))
  }
  return {Task,Chat,answer,resumeLabel}
}
