"""Presentation projection; never changes task/trace records or exports."""
LABELS={'queued':'等待执行','planning':'任务规划','running':'协作执行中','succeeded':'已完成','failed':'执行失败','cancelled':'已取消','interrupted':'已中断','blocked':'上游未完成','incomplete':'部分完成','awaiting_input':'等待用户补充','paused':'已暂停'}


def display_result(task):
    status=task.get('status','');result=task.get('result') or '';recovery=task.get('recovery660') or {}
    if status=='awaiting_input':
        text=recovery.get('question') or result or '请补充任务所需的信息。'
        return '## 需要你补充信息\n\n'+text+'\n\n> '+('在下方输入补充内容，继续同一个协作任务。' if recovery.get('can_resume') else '此任务需要重新确认本地或连接器权限；请在新任务中补充信息。')
    if status=='succeeded':return result or '本次任务已完成，但没有可显示的正文。'
    if status in ('paused','interrupted','failed','cancelled','incomplete'):
        title=LABELS.get(status,status)
        if result:
            if '# 企业对接价值研判报告' in result:
                title='历史报告已交付 · 可补充研究' if status=='incomplete' else '报告已生成 · 存在执行异常' if status=='failed' else title
            return '## '+title+'\n\n'+result
        done=[s for s in task.get('steps',[]) if s.get('status')=='succeeded' and s.get('result')]
        if done:
            return '## '+title+'\n\n> 以下为已完成节点的成果，尚非完整任务结论。\n\n'+'\n\n'.join('### '+str(s['id'])+'\n\n'+s['result'] for s in done)
        return '## '+title+'\n\n当前没有完整成果。可在专家面板查看实际执行记录。'
    done=[s for s in task.get('steps',[]) if s.get('status') in ('succeeded','incomplete','failed') and s.get('result')]
    if done:return '## 正在协作\n\n> 以下为阶段成果（含尚待核验的信息）；最终报告将在任务结束后汇总。\n\n'+'\n\n'.join('### '+str(s['id'])+' · '+LABELS.get(s.get('status'),str(s.get('status')))+'\n\n'+s['result'] for s in done)
    return '## 正在处理你的任务\n\n专家正在规划或执行。完成后的成果会在这里展示。'
