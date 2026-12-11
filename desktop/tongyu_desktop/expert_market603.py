"""Original local vector avatars and catalog-derived labels."""
import hashlib
from PySide6.QtCore import Qt,QSize,QByteArray
from PySide6.QtGui import QPixmap,QPainter
from PySide6.QtSvg import QSvgRenderer

PALETTES=[('#10284a','#315faa','#a5d8ff'),('#113b39','#28796c','#b8f5d6'),('#34234f','#7758ab','#e8d5ff'),('#4b3023','#b36c3d','#ffe0a8'),('#203b56','#357c9d','#b4f1ff')]

def avatar(p,icon):
    seed=int(hashlib.sha256(str(p['id']).encode()).hexdigest()[:8],16)
    a,b,c=PALETTES[seed%len(PALETTES)];name=str(p.get('name',''))
    key='team' if p.get('kind')=='team' else next((k for words,k in [(('论文','写作','文档'),'edit'),(('开发','代码','Python','软件'),'code'),(('研究','科研','实验','文献'),'research'),(('运维','网络','服务器'),'shield'),(('数据','分析'),'library')] if any(w in name for w in words)), 'assistant')
    svg=f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 96 96"><defs><linearGradient id="g" x2="1" y2="1"><stop stop-color="{a}"/><stop offset="1" stop-color="{b}"/></linearGradient></defs><rect width="96" height="96" rx="21" fill="url(#g)"/><circle cx="78" cy="20" r="27" fill="{c}" opacity=".14"/><circle cx="18" cy="83" r="30" fill="{c}" opacity=".1"/><circle cx="48" cy="48" r="32" fill="none" stroke="{c}" stroke-opacity=".25"/><path d="M14 28L28 14M68 82L82 68" stroke="{c}" stroke-width="2" stroke-opacity=".5"/></svg>'
    pix=QPixmap(96,96);pix.fill(Qt.GlobalColor.transparent); painter=QPainter(pix);QSvgRenderer(QByteArray(svg.encode())).render(painter);painter.drawPixmap(24,24,icon(key,c,24).pixmap(QSize(48,48)));painter.end();pix.setDevicePixelRatio(2);return pix

def presentation(p,names):
    category=p.get('category','综合事务');team=p.get('kind')=='team'
    desc=' '.join(str(p.get('description') or p.get('prompt') or ('多岗位协作，按任务动态规划' if team else '按专业职责执行任务')).split())
    if team:
        tags=[str(names.get(x,x))[:10] for x in p.get('members',[])[:3]] or ['多智能体协作']
    else:
        tags=[category,'专业任务']
    return desc,tags
