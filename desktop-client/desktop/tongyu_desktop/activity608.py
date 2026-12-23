"""Pure view-model for real task traces. No GUI dependencies or invented progress."""
import json
import re
from datetime import datetime

LABELS={
    'research.cloud_partial_recovered':'云端响应中断，已保留可核验工具返回',
    'task.incomplete':'\u7814\u7a76\u90e8\u5206\u5b8c\u6210','research.focused_extract':'\u5355\u4efd\u6750\u6599\u7cbe\u7b80\u63d0\u53d6','research.cloud_extract_rejected':'\u4e91\u7aef\u6293\u53d6\u6750\u6599\u672a\u91c7\u4fe1','research.extraction_gap':'\u7814\u7a76\u8bc1\u636e\u7f3a\u53e3',
    'research.material_reused':'已检查相同材料，避免重复提取','research.branch_failure':'企业研究分支异常','research.claim_salvage':'保留有效记录并剔除无效记录','research.query_reused':'复用已检索的真实证据','research.cloud_targeted_extract':'单网页云端补充抓取','research.decision_repair':'根据审核意见自动修订','web.tool.started':'云端工具开始','web.tool.completed':'云端工具返回',
    'task.queued':'任务排队','task.planning':'正在规划任务','task.running':'任务开始执行','task.succeeded':'任务完成','task.failed':'任务失败','task.cancelled':'任务取消','task.interrupted':'任务中断','task.plan_created':'任务依赖图已生成','task.execution_options':'任务执行配置','task.failure_details':'任务异常',
    'agent.running':'节点开始执行','agent.succeeded':'节点完成','agent.failed':'节点失败','agent.blocked':'上游阻塞','agent.cancelled':'节点取消','agent.interrupted':'节点中断','agent.incomplete':'节点部分完成',
    'activity.model.waiting':'等待模型网关','activity.model.stream':'模型流式请求启动','activity.model.thinking':'收到供应商推理事件','activity.model.generating':'模型开始生成正文',
    'model.call':'模型调用结束','model.retry':'模型请求重试','model.failed':'模型请求失败','model.cancelled':'模型请求取消',
    'web.started':'联网任务启动','web.completed':'联网任务结束','web.search.started':'正在检索关键词','web.search.completed':'搜索结果返回','web.fetch.started':'正在读取网页','web.fetch.completed':'网页读取结果',
    'research.search_provider_usage':'搜索服务用量','research.search_summary':'企业检索覆盖汇总','research.evidence':'已记录研究证据','research.model_retry':'研究模型重试','research.structure_valid':'结构化结果校验通过','research.structure_rejected':'结构化结果校验失败，准备修复','research.query_replan':'生成备选检索词','research.followup_failed':'追加检索规划失败','report.citation_check':'报告引用核验','report.citation_repair':'按具体引用错误修订报告',
    'research.company_completed':'企业节点处理完成','research.company_reused':'复用企业检查点','research.company_failed':'企业节点未完成','research.company_deferred':'公开信息不足，保留其他企业成果',
    'plan.validation_failed':'任务计划校验失败','plan.retry':'重新生成任务计划','plan.validated':'任务计划校验通过',
    'harness.tool.request':'工具调用请求','harness.tool.result':'工具调用结果','harness.tool.interrupted':'工具调用中断','harness.tool.cache_hit':'复用任务内文档快照','harness.tool.read_batch':'文档分批读取','harness.context_compaction':'上下文证据压缩','harness.worker_partial':'保留部分分析',
}
STATES={'queued':'排队中','planning':'规划中','running':'执行中','succeeded':'已完成','failed':'执行失败','blocked':'上游阻塞','cancelled':'已取消','interrupted':'已中断','ok':'成功','scheduled':'等待重试','incomplete':'部分完成','completed':'已处理','reused':'已复用','deferred':'信息不足'}


def inline(value):
    text=' '.join(str(value).split())
    return re.sub(r'([\\`*_{}\[\]<>|#])',r'\\\1',text)


def quote(text):
    # Untrusted content displayed in an inert code block, not parsed as UI markup.
    fence='`'*(max([2]+[len(x) for x in re.findall(r'`+',text)])+1)
    return fence+'text\n'+text+'\n'+fence


def clock(value):
    try:return datetime.fromisoformat(value).astimezone().strftime('%H:%M:%S')
    except (ValueError,TypeError,AttributeError):return str(value or '')[:19]


def step_result(step):
    result=step.get('result')
    if not isinstance(result,str) or not result:return ''
    # The planning output is actual completed model JSON. Render its fields;
    # invalid/other output remains visible without inventing missing fields.
    if step.get('id')=='scope':
        try:
            data=json.loads(result)
            if isinstance(data,dict) and isinstance(data.get('scope'),str) and isinstance(data.get('queries'),list):
                parts=['**研究范围**',data['scope']]
                if data.get('clarify'):parts+=['**待用户补充**',str(data['clarify'])]
                parts+=['**检索计划**']
                for i, group in enumerate(data['queries'],1):
                    if isinstance(group,list):parts+=['研究分支 '+str(i)+'：',*[f'- {inline(q)}' for q in group]]
                return '\n\n'.join(parts)
        except (ValueError,TypeError):pass
    return result


def event_line(event, names, all_agents):
    k=event.get('kind','');d=event.get('details') or {};agent=event.get('agent_id')
    sid=d.get('step_id');name=names.get(agent,agent) if agent else '任务调度'
    prefix=clock(event.get('timestamp'))+'  ·  '
    if all_agents:prefix+=str(name)+(' / '+str(sid) if sid else '')+'  ·  '
    status=STATES.get(event.get('status'),event.get('status') or '')
    label=LABELS.get(k,k)
    if event.get('status')=='incomplete' and k in ('research.extraction_gap','research.search_summary','research.cloud_extract_rejected','research.cloud_partial_recovered','agent.incomplete'):
        status='证据待核验' if k!='research.cloud_partial_recovered' else '已保留中间结果'
    info=[]
    for field,caption in [('model','模型'),('attempt','尝试'),('provider','检索源'),('query','检索词'),('url','网址'),('title','标题'),('sources','来源数'),('count','数量'),('tool','工具'),('call','调用序号'),('chars','字符数'),('latency_ms','耗时 ms'),('http_status','HTTP'),('finish_reason','结束原因'),('reason','原因'),('error_type','异常'),('schema_error','校验'),('document_code','文档诊断'),('file_bytes','文件字节数'),('body_xml_bytes','正文 XML 字节数'),('max_parallel_agents','并发上限'),('max_retries','重试次数'),('steps','节点数'),('search_calls','完成搜索工具次数'),('extract_calls','完成抓取工具次数')]:
        if field in d:info.append(caption+'：'+inline(d[field]))
    if isinstance(d.get('errors'),int):info.append('错误数：'+str(d['errors']))
    if isinstance(d.get('usage'),dict) and d['usage']:
        usage=d['usage'];info.append('Token：'+', '.join(inline(a)+'='+str(b) for a,b in usage.items()))
    if isinstance(d.get('company_index'),int) and isinstance(d.get('company_total'),int):info.append('企业进度：'+str(d['company_index'])+' / '+str(d['company_total']))
    if d.get('reused'):info.append('复用检查点')
    if k=='activity.model.stream' and d.get('text_allowed') is False:info.append('授权工具任务：仅记录状态，避免保存工具参数或私有内容')
    if k=='research.evidence' and isinstance(d.get('documents'),list):
        info+=['证据 '+inline(doc.get('id',''))+'：'+inline(doc.get('title',''))+' '+inline(doc.get('url','')) for doc in d['documents']]
    return '**'+inline(prefix+label)+(' · '+inline(status) if status else '')+'**'+('\n\n'+'\n\n'.join(info) if info else '')


def render_activity(task, step, tab, all_agents, names):
    task=task or {};steps=task.get('steps') or []
    activity=task.get('activity608');events=(activity or {}).get('items',[])
    if not all_agents and step:
        # Same expert may execute multiple nodes; isolate on step ID, not agent ID.
        events=[e for e in events if (e.get('details') or {}).get('step_id')==step.get('id') and e.get('agent_id')==step.get('agent_id')]
    else:all_agents=True
    events=sorted(events,key=lambda e:e['id'])
    lines=['## '+('全部智能体 · 实时协作' if all_agents else names.get(step['agent_id'],step['agent_id']))]
    if not all_agents and step:
        lines+=['状态：'+STATES.get(step.get('status'),str(step.get('status','')))+'  ·  依赖：'+(', '.join(step.get('depends_on',[])) or '无上游依赖')]
        if step.get('error'):lines+=['**异常原因**',quote(str(step['error']))]
        if tab in ('all','output') and step.get('instruction'):lines+=['**任务指令**',str(step['instruction'])]
    if activity is None:lines+=['*当前任务尚无 RC6.2 实时轨迹（旧任务或旧版 Brain）。*']
    elif activity.get('error'):lines+=[str(activity['error'])]
    elif activity.get('has_more'):lines+=['*仍有历史事件待加载，下一次查询继续读取。*']
    if tab=='think':lines+=['*以下仅为模型供应商实际返回的推理内容/状态；未开放推理时不会生成虚假思考。*']
    if tab in ('all','output'):lines+=['*实时正文是生成中的草稿（包括未通过审核的尝试），以最终节点成果为准。*']
    visible=[]
    for e in events:
        k=e.get('kind','')
        if tab=='run' and k in ('activity.model.reasoning','activity.model.output'):continue
        if tab=='think' and k not in ('activity.model.thinking','activity.model.reasoning','activity.model.generating','activity.model.stream','model.failed','model.call'):continue
        if tab=='output' and k not in ('activity.model.output','activity.model.generating','model.failed','model.call'):continue
        visible.append(e)
    # Coalesce contiguous chunks of the same attempt/provider/channel only;
    # preserve chronological order across simultaneously running agents.
    groups=[]
    for e in visible:
        k=e.get('kind','');d=e.get('details') or {}
        if k in ('activity.model.output','activity.model.reasoning'):
            key=(k,d.get('call_id'),d.get('provider_call'),d.get('step_id'),e.get('agent_id'))
            if groups and groups[-1][0]==key:groups[-1][2].append(e.get('text',''))
            else:groups.append((key,e,[e.get('text','')]))
        else:groups.append((None,e,[]))
    for key,e,chunks in groups:
        if key is not None:
            d=e.get('details') or {};agent=e.get('agent_id');label='供应商推理' if key[0].endswith('reasoning') else '正文片段'
            who=(str(names.get(agent,agent))+' / '+str(d.get('step_id') or '规划')+' · ') if all_agents else ''
            lines+=['**'+inline(clock(e.get('timestamp'))+' · '+who+label+' · 尝试 '+str(d.get('attempt',1))+' / 请求 '+str(d.get('provider_call',1)))+'**',quote(''.join(chunks))]
        else:lines.append(event_line(e,names,all_agents))
    if not visible:lines+=['*暂无此类实时事件。*']
    if tab in ('all','output','think'):
        chosen=steps if all_agents else ([step] if step else [])
        for s in chosen:
            # Planning is a genuine inspectable decision, also useful when a
            # provider has no reasoning channel. Never label it hidden thought.
            if tab=='think' and s.get('id')!='scope':continue
            value=step_result(s)
            if value:
                lines+=['---','### '+inline(names.get(s['agent_id'],s['agent_id']))+(' · 已生成研究计划' if s.get('id')=='scope' else ' · 节点成果'),value]
            if s.get('error'):lines+=['**异常**：'+inline(s['error'])]
    return '\n\n'.join(lines)
