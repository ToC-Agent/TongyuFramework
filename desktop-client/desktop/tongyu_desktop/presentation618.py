"""Presentation-only helpers for the WorkBuddy-inspired chat layout.

Never modify persisted messages, prompts, account state, or connector payloads.
"""
from datetime import datetime
import re

SIDEBAR_WIDTH = 268
READING_WIDTH = 860
BODY_PT = 11.5
RECENT_HEIGHT = 34


def recent_date(value, now=None):
    """Compact local date; an invalid/missing timestamp displays no date."""
    if not value:
        return ''
    try:
        t = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
        t = t.astimezone()
        now = now.astimezone() if now is not None else datetime.now().astimezone()
        delta = (now.date() - t.date()).days
        if delta == 0:
            return t.strftime('%H:%M')
        if delta == 1:
            return '昨天'
        if t.year == now.year:
            return f'{t.month}月{t.day}日'
        return f'{t.year % 100:02d}/{t.month:02d}/{t.day:02d}'
    except (TypeError, ValueError, OverflowError, OSError):
        return ''


def display_turns(messages):
    """Create an immutable display projection. Do not mutate caller messages."""
    turns = []
    for msg in messages:
        role = 'user' if msg['role'] == 'user' else 'assistant'
        text = msg['content']
        if role == 'user' and text.endswith('[/Tongyu local workspace]') and '\n\n[Tongyu local workspace]\n' in text:
            text = text.split('\n\n[Tongyu local workspace]\n', 1)[0] + '\n\n> 已发送本次授权的工作区文本（随云端会话保存）。'
        reason = msg.get('finish_reason')
        reasons = {'length': '达到模型原生输出上限', 'interrupted': '生成连接中断', 'cancelled': '生成已中止'}
        if reason in reasons:
            text += '\n\n> ' + reasons[reason] + ' · 已保留部分回答，可继续生成。'
        turns.append((role, text))
    return tuple(turns)


def safe_markdown(text):
    # The math view also prohibits resource loading and raw HTML. Preserve
    # the existing display-only omission of ordinary Markdown image links.
    return re.sub(r'!\[[^\]]*\]\([^\n]*?\)', '[图片引用已省略]', text)
