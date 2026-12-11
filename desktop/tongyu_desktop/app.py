"""Owner 1: native Windows Qt workbench. Network I/O is serialized off the UI thread."""
import sys
import os
import uuid
import re
import time
from pathlib import Path
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor
from PySide6.QtCore import QObject, Signal, Slot, Qt, QTimer, QSize, QUrl, QPoint, QEvent
from PySide6.QtGui import QTextDocument, QDesktopServices, QIcon, QPixmap, QPainter, QShortcut, QKeySequence
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtCore import QByteArray
from PySide6.QtWidgets import (QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QFormLayout, QLabel, QLineEdit, QComboBox, QCheckBox, QPushButton, QStackedWidget,
    QListWidget, QListWidgetItem, QPlainTextEdit, QMessageBox, QFileDialog, QTabWidget,
    QInputDialog, QSpinBox, QTextBrowser, QMenu, QFrame, QSizePolicy,
    QListView, QGridLayout, QScrollArea, QSplitter)
from .connection import ConnectionSettings, ConnectionErrorSafe
from .api import BrainError
from .settings import load_preferences
from .client import DesktopClient
from .workflow import Workflow, ACTIVE, TERMINAL
from .history_state import RecentHistory, title_for, stamp
from .executor import run_device_check, ApprovedRead
from .workspace_ui import WorkspaceUI
from .workspace import display_instruction
from .window_geometry import fit_window
from .project_ui import ProjectUI
from .connector_ui import ConnectorGrid
from .market_ui import SkillMarket, hero_cards


# Published team IDs from expert_profiles.py. UI metadata only; availability
# and the real roster come exclusively from the authenticated capabilities API.
TEAM_EXPERT_PROFILES = {
    'literature-expert': ('科研学习', '证据整理 · 文献分析 · 研究发现'),
    'senior-dev-expert': ('技术工程', '架构设计 · 代码实现 · 质量审查'),
    'academic-polish-expert': ('科研学习', '论文润色 · 学术表达 · 逻辑复核'),
}


def public_expert_cards(experts, teams):
    featured = []
    for team in teams:
        if team['id'] not in TEAM_EXPERT_PROFILES:
            continue
        category, description = TEAM_EXPERT_PROFILES[team['id']]
        featured.append({**team, 'kind': 'team', 'description': description,
                         'category': category})
    internal = {aid for team in featured for aid in team['members']
                if aid.startswith('public-')}
    # Do not flatten internal roles into professional employee cards.
    return featured + [{**a, 'kind': 'agent'} for a in experts if a['id'] not in internal]


def expert_category(a):
    ident=a.get('id',''); name=a.get('name','')
    if any(x in name for x in ('运维','Linux','Windows','网络')):return '运维管理'
    if any(x in name for x in ('数据','行业','市场','战略')):return '数据分析'
    if any(x in name for x in ('论文','科研','研究','实验','学术','学习','视觉')):return '科研学习'
    if any(x in name for x in ('开发','代码','架构','模型','智能体','Python','软件')):return '技术工程'
    if any(x in name for x in ('办公','文档','项目','助理')):return '协同办公'
    return '综合事务'


def composer_catalog(agents, caps):
    """Account-scoped picker data; the server is the source of IDs and availability."""
    teams = [{**t, 'kind': 'team',
              'category': TEAM_EXPERT_PROFILES.get(t['id'], ('其他专家团', ''))[0],
              'description': TEAM_EXPERT_PROFILES.get(t['id'], ('', '多岗位协作，按任务动态规划'))[1]}
             for t in caps.get('teams', []) if t.get('enabled', True)]
    cards = public_expert_cards(caps.get('experts', []), teams)
    basic = [a for a in cards if a['kind'] == 'agent' and a.get('enabled', True)]
    private = [{**a, 'kind': 'agent'} for a in agents
               if a.get('scope') == 'private' and a.get('enabled', False)]
    profiles = {(a['kind'], a['id']): a for a in teams + basic + private}
    return profiles, {a['id']: a for a in caps.get('skills', [])}, {a['id']: a for a in caps.get('connectors', [])}


def composer_entries(category, profiles, skills, connectors):
    """Menu row dictionaries; 'kind' distinguishes actual backend identifiers."""
    def row(key, title, sub, icon, payload=None, enabled=True):
        return dict(key=key, title=title, sub=sub, icon=icon, payload=payload, enabled=enabled)
    if category == 'expert':
        def priority(p):
            if p['kind'] == 'team': return 0 if p['id'] in TEAM_EXPERT_PROFILES else 1
            return 2 if p.get('scope') == 'private' else 3
        result = []
        for p in sorted(profiles.values(), key=priority):
            if p['kind'] == 'team':
                sub = '公共数字员工 · '+str(len(p.get('members', [])))+' 个候选岗位' if p['id'] in TEAM_EXPERT_PROFILES else '公共专家团 · '+str(len(p.get('members', [])))+' 个候选岗位'
                icon = {'literature-expert':'research','senior-dev-expert':'code','academic-polish-expert':'edit'}.get(p['id'],'team')
            else:
                sub = '我的专家 · 私人' if p.get('scope') == 'private' else '公共基础岗位 · 单智能体'
                icon = 'profile' if p.get('scope') == 'private' else 'expert'
            result.append(row('profile', p['name'], sub, icon, p))
        return result
    if category == 'skill':
        return [row('skill', a['name'], str(a.get('description','')), 'skill', a) for a in skills.values()]
    if category == 'connector':
        return [row('connector', a['name'], '待接入' if a.get('status') == 'not_implemented' else str(a.get('description','')), 'connector', a,
                    (a['id']=='feishu.cli' and a.get('status') in ('approval_required','available')) or (a['id']=='library.search' and a.get('status')=='available') or (a['id']=='workspace.read_text' and a.get('status') in ('available','approval_required')) or (a['id'] in ('github','gitlab','arxiv','semantic-scholar','openalex','crossref','huggingface') and a.get('status')=='available')) for a in connectors.values()]
    if category == 'mode':
        return [row('chat','普通对话','直接与 Tongyu 对话','assistant'), row('auto','自动团队协作','由 Brain 自动选择岗位','team'), row('advanced','高级任务设置','查看团队、技能及任务历史','mode')]
    if category == 'file':
        return [row('workspace-file','选择工作区文件','从已绑定的本地文件夹选择本次资料','folder'), row('import','导入本地文本','明确授权后保存至个人资料库','paperclip'), row('library','打开资料库','查看或管理已有资料','library')]
    return []


def filter_composer_entries(entries, text):
    terms = text.strip().casefold().split()
    return [e for e in entries if all(t in (' '.join([e['title'], e['sub'], str((e.get('payload') or {}).get('id','')), str((e.get('payload') or {}).get('description',''))])).casefold() for t in terms)]


class Bus(QObject):
    result = Signal(str, object)
    failure = Signal(str, str)
    delta = Signal(str)
    web_progress = Signal(str)


# All icons are original, small vector line icons rendered locally; no external assets.
ICON_PATHS = {
    'thinking': '<path d="M9 18h6M10 21h4M8 15a6 6 0 1 1 8 0l-1 2H9z"/><path d="M12 2V1M4 4l2 2M20 4l-2 2M2 10h2M20 10h2"/>',
    'new': '<rect x="3" y="3" width="18" height="18" rx="5"/><path d="M12 8v8M8 12h8"/>',
    'assistant': '<rect x="4" y="7" width="16" height="14" rx="4"/><path d="M12 3v4M8 12h.1M16 12h.1M9 17h6"/>',
    'expert': '<path d="M12 2l3 6 7 1-5 5 1 7-6-3-6 3 1-7-5-5 7-1z"/>',
    'clock': '<circle cx="12" cy="12" r="9"/><path d="M12 6v6l4 2"/>',
    'library': '<path d="M12 5C8 2 4 3 2 4v15c4-2 7-2 10 0 3-2 6-2 10 0V4c-2-1-6-2-10 1zM12 5v14"/>',
    'discover': '<rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="3" width="7" height="7" rx="1.5"/><rect x="3" y="14" width="7" height="7" rx="1.5"/><path d="M17.5 14v7M14 17.5h7"/>',
    'profile': '<circle cx="12" cy="8" r="4"/><path d="M4 21v-2a8 8 0 0 1 16 0v2"/>',
    'refresh': '<path d="M20 11a8 8 0 1 0-3 7M20 4v7h-7"/>',
    'research': '<rect x="3" y="3" width="13" height="17" rx="2"/><path d="M6 7h7M6 10h5M6 13h4"/><circle cx="16" cy="15" r="4"/><path d="M19 18l3 3"/>',
    'code': '<path d="M8 6l-6 6 6 6M16 6l6 6-6 6M14 4l-4 16"/>',
    'edit': '<path d="M4 4h12M4 4v16h16v-8M9 15l1-4 9-9 3 3-9 9z"/>',
    'team': '<circle cx="12" cy="5" r="3"/><circle cx="5" cy="18" r="3"/><circle cx="19" cy="18" r="3"/><path d="M12 8v4H5v3M12 12h7v3"/>',
    'send': '<path d="M12 20V4M5 11l7-7 7 7"/>',
    'plus': '<path d="M12 5v14M5 12h14"/>',
    'close': '<path d="M6 6l12 12M18 6L6 18"/>',
    'folder': '<path d="M3 7V5a2 2 0 0 1 2-2h5l2 3h7a2 2 0 0 1 2 2v11a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7z"/><path d="M3 8h18"/>',
    'paperclip': '<path d="M20 10l-8 8a5 5 0 0 1-7-7l9-9a3 3 0 0 1 4 4L9 15a1.5 1.5 0 0 1-2-2l8-8"/>',
    'scissors': '<circle cx="6" cy="6" r="3"/><circle cx="6" cy="18" r="3"/><path d="M8 8l13 13M8 16L21 3"/>',
    'mode': '<rect x="3" y="3" width="18" height="18" rx="5"/><path d="M7 12h10M12 7v10"/>',
    'skill': '<path d="M4 20l11-11M10 4l10 10M14 2l8 8M3 15l6 6"/>',
    'connector': '<path d="M10 13a4 4 0 0 0 6 0l4-4a4 4 0 0 0-6-6l-2 2M14 11a4 4 0 0 0-6 0l-4 4a4 4 0 0 0 6 6l2-2"/>',
    'chevron': '<path d="M9 6l6 6-6 6"/>',
    'shield': '<path d="M12 3l8 3v6c0 5-4 8-8 10-4-2-8-5-8-10V6zM8 12l3 3 5-6"/>',
}


def line_icon(name, color='#24495e', size=22):
    body=ICON_PATHS.get(name,ICON_PATHS['expert'])
    svg=f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="{color}" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round">{body}</svg>'
    image=QPixmap(size*2,size*2); image.fill(Qt.GlobalColor.transparent)
    renderer=QSvgRenderer(QByteArray(svg.encode('utf-8')))
    painter=QPainter(image); renderer.render(painter); painter.end(); image.setDevicePixelRatio(2)
    return QIcon(image)


STYLE = """
QWidget { color:#17394b; font-family:'Microsoft YaHei UI','Segoe UI',sans-serif; font-size:14px; }
QMainWindow, QWidget#workspace { background:#fcfefe; }
QWidget#sidebar { background:#e1f1fc; border-right:1px solid #dcecf5; }
QWidget#sidebar QLabel, QWidget#sidebar QListWidget, QWidget#sidebar QPushButton { background:transparent; }
QWidget#taskHome { background:qlineargradient(x1:0,y1:0,x2:0,y2:1,stop:0 #ffffff, stop:0.52 #fbfdfd, stop:1 #eef7fc); }
QWidget#homePanel { background:transparent; }
QLabel#brand { font-size:21px; font-weight:700; color:#173c50; }
QLabel#sectionTitle { font-size:24px; font-weight:600; color:#153648; }
QLabel#homeTitle { font-size:32px; font-weight:700; color:#102f40; }
QLabel#muted { color:#778c98; font-size:12px; }
QLabel#cardTitle { font-size:15px; font-weight:600; color:#16384b; }
QLabel#cardDetail { color:#5e7788; font-size:12px; }
QLabel#tag { color:#54768a; background:#edf5fa; border-radius:4px; padding:3px 6px; font-size:11px; }
QLabel#expertSelected { color:#176489; background:#e2f1fa; border-radius:7px; padding:6px 10px; font-size:12px; font-weight:600; }
QListWidget#navigation, QListWidget#recent, QListWidget#cardList { border:0; background:transparent; padding:0; outline:0; }
QListWidget#navigation::item { padding:6px 9px; border-radius:6px; }
QListWidget#navigation::item:selected { background:#b7e1f8; color:#15384a; }
QListWidget#navigation::item:hover, QListWidget#recent::item:hover { background:#cee7f7; }
QListWidget#recent::item { padding:5px 9px; border-radius:5px; }
QListWidget#recent::item:selected { background:#c0e2f5; }
QWidget#sidebar QPushButton#newTask { text-align:left; border:0; font-weight:600; padding:7px 10px; }
QWidget#sidebar QPushButton#newTask[active="true"] { background:#b7e1f8; }
QWidget#sidebar QPushButton#profile { text-align:left; border:0; }
QPushButton#navAction { text-align:left; border:0; padding:7px 9px; }
QPushButton#navAction:hover { background:#cde8f7; }
QPushButton#flat { border:0; background:transparent; padding:5px 8px; color:#3c6075; }
QPushButton#flat:hover { background:#e9f3f9; }
QPushButton#flat:disabled { color:#9aadb7; }
QFrame#composer { background:#fff; border:1px solid #bdd9e8; border-radius:20px; }
QFrame#composer QPlainTextEdit { border:0; background:transparent; padding:7px; font-size:14px; }
QFrame#composerFoot { background:#dceff9; border:0; border-bottom-left-radius:18px; border-bottom-right-radius:18px; }
QFrame#card { background:#fff; border:1px solid #dce8f0; border-radius:12px; }
QFrame#card[selected='true'] { border:2px solid #4ba3d1; background:#eef8fc; }
QFrame#marketCard { background:white; border:1px solid #dce9f2; border-radius:13px; }
QFrame#marketCard:hover { border:1px solid #a9d2e8; }
QFrame#banner { background:#f1f8fc; border:1px solid #dfebf1; border-radius:10px; }
QPushButton#quickTask { background:#f4f9fc; border:1px solid #e1ecf3; border-radius:17px; padding:8px 13px; text-align:left; }
QPushButton#quickTask:hover { background:#e4f2fa; }
QPushButton#chip { background:#fff; border:1px solid #e1edf3; border-radius:15px; padding:5px 11px; }
QPushButton#chip:checked { background:#dcedf8; color:#1c597e; border-color:#dcedf8; }
QPushButton#thinkingChip { background:#f3f8fc; color:#365a70; border:1px solid #d7e8f0; border-radius:15px; padding:5px 11px; }
QPushButton#thinkingChip[active="true"] { background:#e0eefb; color:#175c91; border-color:#b4d2eb; font-weight:600; }
QPushButton#thinkingChip:hover { background:#dcecf7; }
QPushButton#thinkingChip:disabled { color:#91a4af; background:#f5f8fa; border-color:#e5edf1; }
QPushButton#continue605 { background:#e9f5ff; color:#205c82; border:1px solid #c2deef; border-radius:13px; padding:5px 10px; }
QPushButton#continue605:hover { background:#d3ebfc; }
QPushButton#sendCircle { background:#2089be; color:white; border:0; border-radius:18px; padding:0; }
QPushButton#sendCircle:hover { background:#136e9f; }
QPushButton#sendCircle:disabled { background:#c5e1ef; }
QTabWidget::pane { border:0; background:transparent; }
QTabBar::tab { padding:10px 18px; color:#748895; background:transparent; }
QTabBar::tab:selected { color:#17394b; font-weight:600; border-bottom:2px solid #1c8cc3; }
QLineEdit,QPlainTextEdit,QTextBrowser,QListWidget,QComboBox,QSpinBox { background:#fff; border:1px solid #d5e5ee; border-radius:8px; padding:6px; selection-background-color:#d7ebf7; selection-color:#14394d; }
QLineEdit,QComboBox,QSpinBox { min-height:25px; }
QTextBrowser#conversation { border:0; background:transparent; padding:14px; }
QListWidget::item { padding:7px; border-radius:6px; }
QListWidget::item:selected { background:#e0f0fa; color:#173c50; }
QListWidget#cardList::item { padding:0; border:0; background:transparent; }
QListWidget#cardList::item:selected { background:transparent; }
QPushButton { background:#fff; border:1px solid #d5e5ec; border-radius:8px; padding:7px 12px; }
QPushButton:hover { background:#edf7fc; }
QPushButton#primary { background:#1681b5; color:#fff; border:0; font-weight:600; }
QPushButton#primary:hover { background:#116b9f; }
QPushButton:focus { border:1px solid #7db9dc; }
QPushButton:disabled { color:#93a5af; background:#edf2f5; }
QScrollArea { border:0; background:transparent; }
QWidget#marketContent { background:transparent; }
QScrollBar:vertical { background:transparent; width:8px; margin:0; }
QScrollBar::handle:vertical { background:#c5d9e4; border-radius:4px; min-height:26px; }
QScrollBar::add-line:vertical,QScrollBar::sub-line:vertical { height:0; }
QMenu { background:white; border:1px solid #d5e5ec; padding:5px; }
QMenu::item { padding:8px 22px 8px 12px; border-radius:5px; }
QMenu::item:selected { background:#e1f1fa; }
QSplitter::handle { background:#e4eef5; width:3px; }
QPushButton#composerPlus { background:#edf6fb; border:0; border-radius:17px; padding:0; }
QPushButton#composerPlus:hover, QPushButton#composerPlus[expanded="true"] { background:#dceef8; }
QPushButton#composerPlus:focus { border:1px solid #8bbfdb; }
QFrame#contextChip { background:#eaf4fa; border:1px solid #d2e7f3; border-radius:9px; }
QFrame#contextChip QLabel { background:transparent; color:#235d7b; border:0; padding:3px 2px; font-size:12px; }
QPushButton#chipRemove { background:transparent; border:0; border-radius:9px; padding:0; }
QPushButton#chipRemove:hover { background:#d0e7f5; }
QFrame#composerPopup { background:#ffffff; border:1px solid #dce8f0; border-radius:13px; }
QFrame#popupRight { background:#ffffff; border-left:1px solid #e8eff4; }
QPushButton#popupCategory { background:transparent; border:0; text-align:left; border-radius:7px; padding:7px 10px; }
QPushButton#popupCategory:hover, QPushButton#popupCategory:checked { background:#e6f0f8; color:#16394e; }
QPushButton#popupCategory:disabled { background:transparent; color:#a5b2ba; }
QLineEdit#popupSearch { background:#f1f7fb; border:1px solid #eef3f6; border-radius:8px; padding:4px 10px; min-height:24px; }
QListWidget#popupResults { background:transparent; border:0; padding:0; outline:0; }
QListWidget#popupResults::item { padding:4px 7px; border-radius:7px; }
QListWidget#popupResults::item:hover, QListWidget#popupResults::item:selected { background:#e7f2fa; color:#17394b; }
QListWidget#popupResults::item:disabled { color:#a5b2ba; }
QPushButton#popupFooter { background:transparent; border:0; text-align:left; padding:7px 9px; }
QPushButton#popupFooter:hover { background:#eef6fb; }
QLabel#popupHint { font-size:11px; color:#8196a3; }
QTreeWidget#workspaceTree { border:0; background:transparent; padding:0; outline:0; }
QTreeWidget#workspaceTree::item { min-height:27px; padding:3px 4px; border-radius:5px; }
QTreeWidget#workspaceTree::item:hover, QTreeWidget#workspaceTree::item:selected { background:#cce8f7; color:#173c50; }


"""


class MarkdownView(QTextBrowser):
    """Render untrusted Markdown without opening links or loading resources."""
    def __init__(self):
        super().__init__()
        self.setOpenLinks(False); self.setOpenExternalLinks(False)
        self._source = None
        self.document().setDefaultStyleSheet('p { margin: 6px 0; } table { border: 1px solid #d5e5ec; } td, th { padding: 6px; } pre { background: #eef4f8; padding: 8px; }')

    def loadResource(self, resource_type, name):
        # No local files, remote images, scripts or external resource requests.
        return None

    def render(self, source, follow=False):
        if source == self._source:
            return
        scroll = self.verticalScrollBar()
        old = scroll.value(); bottom = old >= scroll.maximum() - 28
        self._source = source
        safe = re.sub(r'!\[[^\]]*\]\([^\n]*?\)', '[图片引用已省略]', source)
        self.document().setMarkdown(safe, QTextDocument.MarkdownFeature.MarkdownNoHTML | QTextDocument.MarkdownFeature.MarkdownDialectGitHub)
        scroll.setValue(scroll.maximum() if follow and bottom else min(old, scroll.maximum()))

    def clear(self):
        self._source = None
        super().clear()


class CardList(QListWidget):
    """Selectable server-backed card grid. Actions operate on the selected real item."""
    def __init__(self):
        super().__init__()
        self.setObjectName('cardList')
        self.setViewMode(QListView.ViewMode.IconMode)
        self.setMovement(QListView.Movement.Static)
        self.setResizeMode(QListView.ResizeMode.Adjust)
        self.setWrapping(True)
        self.setSpacing(6)
        self.setUniformItemSizes(True)
        self.setGridSize(QSize(250, 128))
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.currentItemChanged.connect(self._highlight)

    def _highlight(self, current=None, previous=None):
        for i in range(self.count()):
            item=self.item(i); card=self.itemWidget(item)
            if card is not None:
                card.setProperty('selected',item is current)
                card.style().unpolish(card); card.style().polish(card)

    def add_card(self, data, title, description, meta):
        item=QListWidgetItem(); item.setSizeHint(QSize(238,116)); item.setData(Qt.ItemDataRole.UserRole,data)
        # Store searchable text in a role, and avoid rich-text tooltips from arbitrary prompts.
        item.setData(Qt.ItemDataRole.UserRole.value+1,title+'\n'+description+'\n'+meta); self.addItem(item)
        card=QFrame(); card.setObjectName('card'); card.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        layout=QVBoxLayout(card); layout.setContentsMargins(12,9,12,9); layout.setSpacing(3)
        for text,style in ((title[:28]+('…' if len(title)>28 else ''),'cardTitle'),(description[:58]+('…' if len(description)>58 else ''),'cardDetail'),(meta,'muted')):
            label=QLabel(text); label.setTextFormat(Qt.TextFormat.PlainText); label.setObjectName(style); label.setWordWrap(True); layout.addWidget(label)
        layout.addStretch(1); self.setItemWidget(item,card)
        return item

    def filter_text(self, query):
        query=query.strip().casefold()
        for i in range(self.count()):
            item=self.item(i); item.setHidden(bool(query and query not in str(item.data(Qt.ItemDataRole.UserRole.value+1)).casefold()))
        if self.currentItem() and self.currentItem().isHidden():
            self.setCurrentRow(-1)


# Descriptions describe supported roles, not claims that tools have already run.
MARKET_TEXT = {
    'literature-expert': ('research','#e8eefb','#416eaf','面向研究选题、证据整理、方法对比与研究空白分析。'),
    'senior-dev-expert': ('code','#e4f2e9','#387f69','从需求与软件架构到代码实现建议、测试设计和审查。'),
    'academic-polish-expert': ('edit','#eeeafa','#7861a7','优化论文结构、学术表达、逻辑和术语一致性。'),
}


class MarketGrid(QScrollArea):
    """Responsive catalog from authenticated API data, with real per-card actions."""
    def __init__(self, use, details):
        super().__init__()
        self.use=use; self.details=details; self.profiles=[]; self.names={}; self.widgets=[]
        self.query=''; self.category='全部'; self.columns=0; self.order='综合'
        self.setWidgetResizable(True); self.setFrameShape(QFrame.Shape.NoFrame); self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        inner=QWidget(); inner.setObjectName('marketContent'); self.setWidget(inner)
        self.grid=QGridLayout(inner); self.grid.setContentsMargins(1,4,5,6); self.grid.setHorizontalSpacing(14); self.grid.setVerticalSpacing(14)
        self.grid.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.empty=QLabel('暂无匹配专家'); self.empty.setObjectName('muted'); self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty.setMinimumHeight(120); self.grid.addWidget(self.empty,0,0)

    def set_profiles(self, profiles, names):
        if self.profiles==profiles and self.names==names:return
        self.profiles=list(profiles); self.names=dict(names)
        for widget,_ in self.widgets:
            self.grid.removeWidget(widget); widget.hide(); widget.deleteLater()
        self.widgets=[]
        for p in profiles:self.widgets.append((self.make_card(p),p))
        self.reflow()

    def clear(self):
        self.set_profiles([],{}); self.filter_text(''); self.set_category('全部')

    def filter_text(self,text):
        self.query=text.strip().casefold(); self.reflow()

    def set_category(self,category):
        self.category=category; self.reflow()

    def set_sort(self,order):
        self.order=order; self.reflow()

    def resizeEvent(self,event):
        super().resizeEvent(event)
        if hasattr(self,'grid') and self.column_count()!=self.columns:self.reflow()

    def column_count(self):
        return max(1,min(3,(max(1,self.viewport().width())+14)//315))

    def reflow(self):
        if not hasattr(self,'empty'):return
        cols=self.column_count(); self.columns=cols
        for j in range(3):self.grid.setColumnStretch(j,1 if j<cols else 0)
        count=0; self.grid.removeWidget(self.empty)
        ordered=sorted(self.widgets,key=lambda pair:str(pair[1].get('name',''))) if self.order=='名称' else (sorted(self.widgets,key=lambda pair:int(pair[1].get('catalog_version') or 0),reverse=True) if self.order=='目录版本' else self.widgets)
        for widget,p in ordered:
            self.grid.removeWidget(widget)
            names=' '.join(self.names.get(x,x) for x in p.get('members',[]))
            text=' '.join(str(p.get(k,'')) for k in ('name','description','category','id'))+' '+names
            show=(self.category=='全部' or p.get('category')==self.category) and (not self.query or self.query in text.casefold())
            widget.setVisible(show)
            if show:self.grid.addWidget(widget,count//cols,count%cols); count+=1
        self.empty.setVisible(not count)
        if not count:self.grid.addWidget(self.empty,0,0,1,cols)

    def make_card(self,p):
        from .expert_market603 import avatar, presentation
        team=p.get('kind')=='team'
        title_text=str(p['name']); category=p.get('category','综合事务')
        desc,tags= presentation(p,self.names)
        card=QFrame();card.setObjectName('marketCard');card.setFixedHeight(158)
        card.setMinimumWidth(0);card.setSizePolicy(QSizePolicy.Policy.Expanding,QSizePolicy.Policy.Fixed)
        v=QVBoxLayout(card);v.setContentsMargins(18,16,18,12);v.setSpacing(10)
        head=QHBoxLayout();head.setSpacing(12)
        image=QLabel();image.setFixedSize(48,48);image.setPixmap(avatar(p,line_icon));head.addWidget(image)
        col=QVBoxLayout();col.setSpacing(5)
        title=QLabel(title_text);title.setTextFormat(Qt.TextFormat.PlainText);title.setObjectName('cardTitle');title.setStyleSheet('font-size:16px;font-weight:600;');title.setToolTip(title_text);title.setMinimumWidth(0);title.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Preferred);col.addWidget(title)
        body=QLabel(desc);body.setTextFormat(Qt.TextFormat.PlainText);body.setObjectName('cardDetail');body.setToolTip(desc);body.setMinimumWidth(0);body.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Preferred);col.addWidget(body);head.addLayout(col,1);v.addLayout(head)
        row=QHBoxLayout();row.setSpacing(5)
        for text in tags[:3]:
            tag=QLabel(text);tag.setTextFormat(Qt.TextFormat.PlainText);tag.setObjectName('tag');row.addWidget(tag)
        row.addStretch(1);v.addLayout(row);v.addStretch(1)
        foot=QHBoxLayout();m=QLabel(f'{len(p.get("members",[]))} 个协作岗位' if team else '公共专家');m.setObjectName('muted');foot.addWidget(m,1)
        for text,fn in [('详情',self.details),('使用 ›',self.use)]:
            btn=QPushButton(text);btn.setObjectName('flat');btn.clicked.connect(lambda checked=False,a=p,f=fn:f(a));foot.addWidget(btn)
        v.addLayout(foot);return card



class ComposerPopup(QFrame):
    """Native two-column popup, anchored to the composer + control.

    Hover or click a category to open its searchable side panel. No navigation
    or submission occurs merely by opening the popup.
    """
    CATEGORIES = [('file','添加文件','paperclip'),('screenshot','截图提问','scissors'),
                  ('mode','模式','mode'),('expert','专家','expert'),
                  ('skill','技能','skill'),('connector','连接器','connector')]
    SEARCH_LABELS = {'expert':'搜索专家','skill':'搜索技能','connector':'搜索连接器','mode':'搜索模式','file':'搜索操作'}

    def __init__(self, owner, anchor):
        super().__init__(owner, Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint)
        self.setObjectName('composerPopup'); self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.owner=owner; self.anchor=anchor; self.category=None; self.rows=[]; self.picked=False
        self.category_buttons={}
        outer=QHBoxLayout(self); outer.setContentsMargins(7,7,7,7); outer.setSpacing(6)
        left=QWidget(); left.setFixedWidth(184); lv=QVBoxLayout(left); lv.setContentsMargins(1,1,1,1); lv.setSpacing(2)
        for key, title, icon in self.CATEGORIES:
            if key=='mode':
                sep=QFrame(); sep.setFixedHeight(1); sep.setStyleSheet('background:#e6edf2;border:0;'); lv.addWidget(sep); lv.addSpacing(3)
            b=QPushButton(title + ('（待接入）' if key=='screenshot' else '    ›'))
            b.setObjectName('popupCategory'); b.setIcon(line_icon(icon,size=18)); b.setIconSize(QSize(18,18)); b.setMinimumHeight(36)
            b.setCheckable(key!='screenshot'); b.setProperty('popupCategoryKey',key)
            if key=='screenshot':
                b.setEnabled(False); b.setToolTip('截图提问尚未接入，不会上传截图。')
            else:
                b.installEventFilter(self); b.clicked.connect(lambda checked=False,k=key:self.select_category(k, True))
            self.category_buttons[key]=b; lv.addWidget(b)
        outer.addWidget(left,0,Qt.AlignmentFlag.AlignBottom)
        self.right=QFrame(); self.right.setObjectName('popupRight'); self.right.setFixedSize(284,330)
        rv=QVBoxLayout(self.right); rv.setContentsMargins(9,3,2,2); rv.setSpacing(5)
        bar=QHBoxLayout(); bar.setSpacing(4)
        self.search=QLineEdit(); self.search.setObjectName('popupSearch'); self.search.setFixedHeight(34); self.search.installEventFilter(self); bar.addWidget(self.search,1)
        self.refresh=QPushButton(); self.refresh.setObjectName('flat'); self.refresh.setFixedSize(31,32); self.refresh.setIcon(line_icon('refresh',size=17)); self.refresh.setToolTip('从 Brain 刷新目录'); self.refresh.clicked.connect(self.refresh_catalog); bar.addWidget(self.refresh)
        rv.addLayout(bar)
        self.results=QListWidget(); self.results.setObjectName('popupResults'); self.results.setIconSize(QSize(23,23)); self.results.setSpacing(1); self.results.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff); self.results.setTextElideMode(Qt.TextElideMode.ElideRight); self.results.setWordWrap(True)
        self.results.itemClicked.connect(self.pick_item); self.results.itemActivated.connect(self.pick_item); self.results.installEventFilter(self); rv.addWidget(self.results,1)
        self.empty=QLabel('暂无匹配结果'); self.empty.setObjectName('popupHint'); self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter); self.empty.hide(); rv.addWidget(self.empty)
        self.hint=QLabel(); self.hint.setObjectName('popupHint'); self.hint.setWordWrap(True); rv.addWidget(self.hint)
        self.footer=QPushButton('召唤更多专家  ›'); self.footer.setObjectName('popupFooter'); self.footer.clicked.connect(self.open_more); rv.addWidget(self.footer)
        outer.addWidget(self.right); self.right.hide()
        self.search.textChanged.connect(self.filter_results)

    def show_at_anchor(self):
        self.adjustSize(); self.show(); self.reposition(); self.raise_(); self.activateWindow(); self.category_buttons['file'].setFocus()

    def reposition(self):
        self.layout().activate();self.adjustSize()
        point=self.anchor.mapToGlobal(QPoint(0,0)); screen=QApplication.screenAt(point) or self.anchor.screen()
        bounds=screen.availableGeometry()
        if self.right.isVisible():
            self.right.setFixedHeight(min(330,max(160,bounds.height()-32)));self.layout().activate();self.adjustSize()
        x=max(bounds.left()+4,min(point.x(),bounds.right()-self.width()-3))
        y=point.y()-self.height()-8
        if y<bounds.top()+4:
            y=point.y()+self.anchor.height()+8
        y=max(bounds.top()+4,min(y,bounds.bottom()-self.height()-3))
        self.move(x,y)

    def select_category(self, category, focus=False):
        if self.picked:return
        for key, button in self.category_buttons.items(): button.setChecked(key==category)
        if self.category != category:
            self.category=category
            self.rows=composer_entries(category,self.owner._catalog_profiles,self.owner._composer_skills,self.owner._composer_connectors)
            self.search.blockSignals(True); self.search.clear(); self.search.setPlaceholderText(self.SEARCH_LABELS.get(category,'搜索')); self.search.blockSignals(False)
            self.refresh.setVisible(category in ('expert','skill','connector'))
            self.footer.setText({'expert':'召唤更多专家  ›','skill':'查看全部技能  ›','connector':'查看全部连接器  ›'}.get(category,''))
            self.footer.setVisible(category in ('expert','skill','connector'))
            hint={'expert':'选中后添加至输入框，不会自动发送。','skill':'选中的技能随下一次协作任务提交。','connector':'仅显示现有能力，未接入的服务不可调用。','mode':'任务模式可随时切换。','file':'当前仅支持导入资料库；尚不支持文件直接随消息发送。'}.get(category,'')
            self.hint.setText(hint); self.filter_results(''); self.right.show(); self.reposition()
        if focus:self.search.setFocus()

    def filter_results(self, text):
        self.results.clear()
        rows=filter_composer_entries(self.rows,text)
        for e in rows:
            color=MARKET_TEXT.get((e.get('payload') or {}).get('id'),('', '', '#416b87',''))[2]
            item=QListWidgetItem(line_icon(e['icon'],color,size=21),e['title']+'\n'+e['sub'])
            item.setData(Qt.ItemDataRole.UserRole,e); item.setSizeHint(QSize(245,46))
            if not e['enabled']:item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEnabled & ~Qt.ItemFlag.ItemIsSelectable)
            self.results.addItem(item)
        self.empty.setVisible(not rows)
        for i in range(self.results.count()):
            if self.results.item(i).data(Qt.ItemDataRole.UserRole)['enabled']:
                self.results.setCurrentRow(i); break

    def eventFilter(self, watched, event):
        if event.type()==QEvent.Type.Enter and watched in self.category_buttons.values() and watched.isEnabled():
            self.select_category(watched.property('popupCategoryKey'))
        if event.type()==QEvent.Type.KeyPress:
            key=event.key()
            if key==Qt.Key.Key_Escape:
                self.close(); return True
            if watched is self.search and key in (Qt.Key.Key_Down,Qt.Key.Key_Up):
                direction=1 if key==Qt.Key.Key_Down else -1
                index=self.results.currentRow()+direction
                while 0<=index<self.results.count():
                    if self.results.item(index).data(Qt.ItemDataRole.UserRole)['enabled']:
                        self.results.setCurrentRow(index); break
                    index+=direction
                return True
            if watched is self.search and key in (Qt.Key.Key_Return,Qt.Key.Key_Enter):
                self.pick_item(self.results.currentItem()); return True
        return super().eventFilter(watched,event)

    def mousePressEvent(self,event):
        if not self.rect().contains(event.position().toPoint()):
            self.setAttribute(Qt.WidgetAttribute.WA_NoMouseReplay,True); self.close(); event.accept(); return
        super().mousePressEvent(event)

    def keyPressEvent(self,event):
        if event.key()==Qt.Key.Key_Escape:self.close(); return
        super().keyPressEvent(event)

    def pick_item(self,item):
        if self.picked or item is None:return
        row=item.data(Qt.ItemDataRole.UserRole)
        if not row or not row['enabled']:return
        self.picked=True;owner=self.owner;self.close()
        QTimer.singleShot(0,lambda:owner.apply_composer_choice(row))

    def open_more(self):
        category=self.category
        owner=self.owner;self.close();QTimer.singleShot(0,lambda:owner.open_capability_market(category))

    def refresh_catalog(self):
        category=self.category
        owner=self.owner;self.close();QTimer.singleShot(0,lambda:owner.open_composer_menu(force=True,category=category))

    def hideEvent(self,event):
        # Qt.Popup can hide on an outside click without a close event.
        self.owner.set_composer_expanded(False)
        super().hideEvent(event)


class Window(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle('Tongyu Desktop')
        # The main window must always use a native movable title bar; popups alone
        # use FramelessWindowHint. Work within the screen's logical usable bounds.
        self.setWindowFlags(Qt.WindowType.Window | Qt.WindowType.WindowTitleHint |
                            Qt.WindowType.WindowSystemMenuHint | Qt.WindowType.WindowMinMaxButtonsHint |
                            Qt.WindowType.WindowCloseButtonHint)
        self.resize(1200, 760)
        self.setMinimumSize(640, 420)
        self.recover_shortcut=QShortcut(QKeySequence('Ctrl+Shift+M'),self)
        self.recover_shortcut.setContext(Qt.ShortcutContext.WindowShortcut)
        self.recover_shortcut.activated.connect(self.recover_window)
        self.client = DesktopClient()
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix='tongyu-net')
        self.poll_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix='tongyu-task')
        self.recent_state=RecentHistory();self._monitor_id=None;self._monitor_snapshot=None
        self._view_snapshot=None;self._pending_task_title=None;self._pending_task_source=None;self._leaving=False
        self.bus = Bus()
        self.bus.result.connect(self.on_result)
        self.bus.failure.connect(self.on_failure)
        self.bus.delta.connect(self.append_delta)
        self.bus.web_progress.connect(self.show_web_progress)
        self.busy = False
        self.session_id = None
        self.logged_in = False
        self.task_id = None
        self.task_active = False
        self.poll_inflight = False
        self._messages = []
        self._pending_message = None
        self._last_task_text = None
        self._task_generation = 0
        self._agent_names = {}
        self._catalog_profiles = {}
        self._chosen_expert = None
        self._composer_skills = {}; self._composer_connectors = {}; self._composer_catalog_at = None
        self._composer_skill = None; self._composer_query = None; self._composer_mode = 'chat'
        self._composer_popup = None; self._composer_pending_category = None
        self._steps_snapshot = None
        self._task_profile_names = {}
        self._pending_profile_name = None
        self.render_timer = QTimer(self); self.render_timer.setSingleShot(True)
        self.render_timer.setInterval(100); self.render_timer.timeout.connect(self.render_conversation)
        self.task_timer = QTimer(self)
        self.task_timer.setInterval(2000)
        self.task_timer.timeout.connect(self.poll_task)
        self.pages = QStackedWidget()
        # Some stacked pages have large minimum size hints. Put the stack into
        # a resizable scroll viewport rather than letting them force the OS
        # window above the screen. Normal-sized displays need no extra scrolling.
        self.screen_scroll=QScrollArea()
        self.screen_scroll.setWidgetResizable(True)
        self.screen_scroll.setMinimumSize(0,0)
        self.screen_scroll.setWidget(self.pages)
        self.setCentralWidget(self.screen_scroll)
        self.workspace=WorkspaceUI(self,line_icon)
        self.project_tools=ProjectUI(self)
        self.build_login()
        self.build_chat()
        self.statusBar().showMessage('等待连接')
        settings, user, remember = load_preferences()
        self.admin_ssh='--admin-ssh' in sys.argv
        self.brain_url=os.environ.get('TONGYU_BRAIN_URL','').strip()
        self.mode.setCurrentIndex(3 if '--dev' in sys.argv else 2 if '--demo' in sys.argv else 0 if self.admin_ssh else 4 if self.brain_url else 1)
        self.mode.setVisible(self.admin_ssh)
        self.form.labelForField(self.mode).setVisible(self.admin_ssh)
        self.host.setText(settings.host or 'ssh.zzai.scnet.cn')
        self.port.setText(str(settings.port))
        self.ssh_user.setText(settings.ssh_user)
        self.known_hosts.setText(settings.known_hosts)
        self.username.setText(user)
        self.remember.setChecked(remember and ((self.admin_ssh and settings.mode=='ssh') or (self.mode.currentIndex()==4 and settings.mode=='https' and settings.brain_url==self.brain_url)))
        self.update_mode()
        if '--demo' in sys.argv:
            QTimer.singleShot(100, lambda: self.connect_account(False))
        elif self.remember.isChecked() and user:
            QTimer.singleShot(100, lambda: self.connect_account(True))

    def recover_window(self):
        """Fit once on startup or on demand; never fight user drag/resize."""
        if self.isMaximized() or self.isMinimized() or self.isFullScreen():self.showNormal()
        screen=self.screen() or QApplication.primaryScreen()
        if screen is None:return
        avail=screen.availableGeometry()
        frame=self.frameGeometry(); client=self.geometry()
        decoration=(max(0,frame.width()-client.width()),max(0,frame.height()-client.height()))
        x,y,w,h=fit_window((avail.x(),avail.y(),avail.width(),avail.height()),decoration)
        self.setMinimumSize(min(640,w),min(420,h))
        self.resize(w,h);self.move(x,y)

    def build_login(self):
        self.login_page = QWidget()
        layout = QVBoxLayout(self.login_page)
        layout.addStretch(1)
        panel = QWidget(); panel.setObjectName('loginPanel')
        panel.setMinimumWidth(460); panel.setMaximumWidth(590)
        panel.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        form_layout = QVBoxLayout(panel)
        form_layout.setSpacing(12)
        form_layout.setContentsMargins(24, 20, 24, 20)
        title = QLabel('Tongyu'); title.setObjectName('brand'); form_layout.addWidget(title)
        sub = QLabel('个人智能体 · 安全连接云端大脑'); sub.setObjectName('muted'); form_layout.addWidget(sub)
        form = QFormLayout(); self.form=form; form.setVerticalSpacing(12)
        form.setHorizontalSpacing(14)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self.mode = QComboBox(); self.mode.addItems(['自动 SSH 隧道', '已有本地端口转发（首次真实联调）', '离线演示（无服务器）', '本地开发联调（模拟模型，18761）','HTTPS 云端服务'])
        form.addRow('连接方式', self.mode)
        self.host = QLineEdit(); form.addRow('SSH 主机', self.host)
        self.port = QLineEdit(); form.addRow('SSH 端口', self.port)
        self.ssh_user = QLineEdit(); form.addRow('SSH 用户名', self.ssh_user)
        self.ssh_password = QLineEdit(); self.ssh_password.setEchoMode(QLineEdit.EchoMode.Password); form.addRow('SSH 密码', self.ssh_password)
        self.known_hosts = QLineEdit(); form.addRow('已验证主机密钥', self.known_hosts)
        self.username = QLineEdit(); self.username.setPlaceholderText('例如 owner'); form.addRow('Tongyu 账号', self.username)
        self.password = QLineEdit(); self.password.setEchoMode(QLineEdit.EchoMode.Password); form.addRow('Tongyu 密码', self.password)
        # TONGYU_LOGIN_LAYOUT_FIX_V053
        for field in (self.host, self.port, self.ssh_user, self.ssh_password,
                      self.known_hosts, self.username, self.password):
            field.setMinimumHeight(42)
            field.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            field.setStyleSheet("QLineEdit { font-size:14px; padding:5px 10px; }")
        self.mode.setMinimumHeight(42)
        form_layout.addLayout(form)
        self.remember = QCheckBox('记住登录令牌（Windows 凭据管理器）'); form_layout.addWidget(self.remember)
        self.help = QLabel('首次连接须已通过可信渠道确认 SSH 主机密钥。Tongyu 密码不会保存在本地。直接使用 Tongyu 账号注册和登录。'); self.help.setWordWrap(True); self.help.setObjectName('muted'); form_layout.addWidget(self.help)
        self.login = QPushButton('连接并登录'); self.login.setObjectName('primary'); self.login.clicked.connect(lambda: self.connect_account(False)); form_layout.addWidget(self.login)
        self.resume_button = QPushButton('使用已保存凭据连接'); self.resume_button.clicked.connect(lambda: self.connect_account(True)); form_layout.addWidget(self.resume_button)
        self.register_button = QPushButton('注册新账号'); self.register_button.clicked.connect(self.register_account); form_layout.addWidget(self.register_button)
        self.mode.currentIndexChanged.connect(self.update_mode)
        self.password.returnPressed.connect(lambda: self.connect_account(False))
        layout.addWidget(panel, alignment=Qt.AlignmentFlag.AlignHCenter)
        layout.addStretch(1)
        self.pages.addWidget(self.login_page)

    def update_mode(self, *_):
        ssh = self.mode.currentIndex()==0 and getattr(self,'admin_ssh',False)
        for w in (self.host,self.port,self.ssh_user,self.ssh_password,self.known_hosts):
            w.setVisible(ssh); self.form.labelForField(w).setVisible(ssh); w.setEnabled(ssh)
        secure=ssh or self.mode.currentIndex()==4
        self.remember.setEnabled(secure); self.resume_button.setEnabled(secure)
        demo=self.mode.currentIndex()==2
        self.username.setEnabled(not demo); self.password.setEnabled(not demo); self.register_button.setEnabled(not demo)
        if not secure: self.remember.setChecked(False)
        if demo: label='离线演示：不联网、不持久化。'
        elif self.mode.currentIndex()==3: label='本地联调（模拟模型），请启动 dev_server.bat；直接注册。'
        elif ssh: label='负责人 SSH 联调：须核验主机密钥；SSH 凭据不向普通用户分发。'
        elif self.mode.currentIndex()==4: label='已配置 HTTPS 服务：'+getattr(self,'brain_url','')+'。直接注册或登录。'
        else: label='负责人联调：使用已有 18760 本地转发；普通用户需管理员配置 HTTPS 服务。'
        self.help.setText(label)

    def build_chat(self):
        self.chat_page=QWidget(); outer=QHBoxLayout(self.chat_page); outer.setContentsMargins(0,0,0,0); outer.setSpacing(0)
        sidebar=QWidget(); sidebar.setObjectName('sidebar'); sidebar.setFixedWidth(242)
        side=QVBoxLayout(sidebar); side.setContentsMargins(12,20,12,12); side.setSpacing(5)
        brand=QLabel('Tongyu'); brand.setObjectName('brand'); side.addWidget(brand)
        version=QLabel('0.6.0 RC5  ·  个人工作台'); version.setObjectName('muted'); side.addWidget(version)
        side.addSpacing(13)
        self.new=QPushButton('新建任务'); self.new.setIcon(line_icon('new')); self.new.setIconSize(QSize(18,18)); self.new.setObjectName('newTask'); self.new.setProperty('active',True); self.new.setMinimumHeight(36); self.new.clicked.connect(self.open_new_task); side.addWidget(self.new)
        self.nav=QListWidget(); self.nav.setObjectName('navigation'); self.nav.setIconSize(QSize(18,18)); self.nav.setSpacing(1)
        self.nav.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff); self.nav.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        for title,icon in [('助理','assistant'),('专家·技能·连接器','expert'),('定时任务','clock'),('资料库','library')]:
            item=QListWidgetItem(line_icon(icon),title); item.setSizeHint(QSize(180,35)); self.nav.addItem(item)
        self.nav.setFixedHeight(148); self.nav.currentRowChanged.connect(self.navigate); side.addWidget(self.nav)
        discover=QPushButton('发现   ›'); discover.setIcon(line_icon('discover')); discover.setIconSize(QSize(18,18)); discover.setObjectName('navAction'); discover.clicked.connect(self.show_discover_menu); self.discover_button=discover; side.addWidget(discover)
        side.addSpacing(19)
        recent_header=QHBoxLayout(); recent_label=QLabel('最近'); recent_label.setObjectName('muted'); recent_header.addWidget(recent_label); recent_header.addStretch(1)
        self.refresh=QPushButton(); self.refresh.setIcon(line_icon('refresh')); self.refresh.setObjectName('flat'); self.refresh.setFixedSize(28,28); self.refresh.setToolTip('刷新历史'); self.refresh.clicked.connect(self.refresh_history); recent_header.addWidget(self.refresh); self.history_delete=QPushButton('···');self.history_delete.setObjectName('flat');self.history_delete.setFixedSize(28,28);self.history_delete.setToolTip('管理选中的会话或协作任务');self.history_delete.clicked.connect(self.selected_history_menu);recent_header.addWidget(self.history_delete);side.addLayout(recent_header)
        self.sessions=QListWidget(); self.sessions.setObjectName('recent'); self.sessions.itemClicked.connect(lambda item:self.select_session(item,None));self.sessions.itemActivated.connect(lambda item:self.select_session(item,None));self.sessions.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu);self.sessions.customContextMenuRequested.connect(self.recent_menu);side.addWidget(self.sessions,1)
        self.delete_shortcut=QShortcut(QKeySequence('Delete'),self.sessions);self.delete_shortcut.setContext(Qt.ShortcutContext.WidgetShortcut);self.delete_shortcut.activated.connect(self.delete_selected_history)
        history_button=QPushButton('协作任务记录'); history_button.setIcon(line_icon('team')); history_button.setObjectName('navAction'); history_button.clicked.connect(self.open_task_history); side.addWidget(history_button)
        groups=QLabel('分组'); groups.setObjectName('muted'); groups.setToolTip('本机项目分组与关联任务'); side.addWidget(groups)
        self.workspace.sidebar(side)
        side.addSpacing(5)
        self.identity=QLabel(''); self.identity.setTextFormat(Qt.TextFormat.PlainText); self.identity.setWordWrap(True); self.identity.setObjectName('muted'); side.addWidget(self.identity)
        self.profile=QPushButton('个人设置   ···'); self.profile.setIcon(line_icon('profile')); self.profile.setObjectName('profile'); self.profile.clicked.connect(self.open_profile); side.addWidget(self.profile)
        outer.addWidget(sidebar)
        self.work_pages=QStackedWidget(); self.work_pages.setObjectName('workspace'); outer.addWidget(self.work_pages,1); self.work_pages.currentChanged.connect(self.update_home_highlight)
        self.task_tabs=QTabWidget(); self.task_tabs.tabBar().hide(); self.work_pages.addWidget(self.task_tabs)
        body=QWidget(); body.setObjectName('taskHome'); content=QVBoxLayout(body); content.setContentsMargins(32,18,32,13); content.setSpacing(10)
        self.heading=QLabel('新任务'); self.heading.setTextFormat(Qt.TextFormat.PlainText); self.heading.setObjectName('sectionTitle'); content.addWidget(self.heading); self.heading.hide()
        self.home_panel=QWidget(); self.home_panel.setObjectName('homePanel'); home=QVBoxLayout(self.home_panel); home.setContentsMargins(0,0,0,0); home.setSpacing(18)
        home.addStretch(1)
        welcome=QLabel('Tongyu，我帮你'); welcome.setObjectName('homeTitle'); welcome.setAlignment(Qt.AlignmentFlag.AlignCenter); home.addWidget(welcome)
        chips=QHBoxLayout(); chips.setSpacing(8); chips.addStretch(1)
        for title,prompt in [('创作文档','请帮我起草一份结构化工作方案。'),('分析数据','请制定一份数据分析计划。'),('代码开发','请帮我设计一个 Python 项目的实现方案。'),('科研调研','请帮我设计科研任务的调研和实验方案。'),('论文润色','请帮我润色下面的学术论文段落：')]:
            b=QPushButton(title); b.setObjectName('chip'); b.clicked.connect(lambda checked=False,t=prompt:self.input.setPlainText(t)); chips.addWidget(b)
        chips.addStretch(1); home.addLayout(chips); content.addWidget(self.home_panel,2)
        self.output=MarkdownView(); self.output.setObjectName('conversation'); content.addWidget(self.output,5); self.output.hide()
        composer=QFrame(); composer.setObjectName('composer'); composer.setMaximumWidth(800); composer.setSizePolicy(QSizePolicy.Policy.Expanding,QSizePolicy.Policy.Preferred)
        comp=QVBoxLayout(composer); comp.setContentsMargins(14,11,14,10); comp.setSpacing(5)
        self.selection_strip=QWidget(); self.selection_strip.setStyleSheet('background:transparent;'); selection=QHBoxLayout(self.selection_strip); selection.setContentsMargins(0,0,0,0); selection.setSpacing(6)
        self.expert_box,self.expert_chip,self.remove_expert=self.make_context_chip(self.clear_expert,'移除专家')
        self.mode_box,self.mode_chip,_=self.make_context_chip(lambda:self.set_composer_mode('chat'),'恢复普通对话并清除所选能力')
        self.skill_box,self.skill_chip,_=self.make_context_chip(self.clear_composer_skill,'移除技能')
        self.query_box,self.query_chip,_=self.make_context_chip(self.clear_composer_query,'移除资料检索')
        for box in (self.expert_box,self.mode_box,self.skill_box,self.query_box):selection.addWidget(box); box.hide()
        self.project_tools.composer_chip(selection)
        selection.addStretch(1); comp.addWidget(self.selection_strip); self.selection_strip.hide()
        self.input=QPlainTextEdit(); self.input.setPlaceholderText('今天帮你做些什么？ 点击 + 添加专家、技能、连接器'); self.input.setFixedHeight(108); comp.addWidget(self.input)
        row=QHBoxLayout(); row.setSpacing(5)
        self.composer_plus=QPushButton(); self.composer_plus.setObjectName('composerPlus'); self.composer_plus.setFixedSize(34,34); self.composer_plus.setIcon(line_icon('plus',size=21)); self.composer_plus.setIconSize(QSize(21,21)); self.composer_plus.setAccessibleName('添加文件、专家、技能和连接器'); self.composer_plus.setToolTip('添加文件、专家、技能、连接器'); self.composer_plus.clicked.connect(lambda:self.open_composer_menu()); row.addWidget(self.composer_plus)
        row.addStretch(1)
        self._effort605=None;self._levels605=[]
        self.thinking605=QPushButton('模型默认 ▾');self.thinking605.setObjectName('thinkingChip');self.thinking605.setIcon(line_icon('thinking','#367fa8',18));self.thinking605.setIconSize(QSize(18,18));self.thinking605.setAccessibleName('思考模式');self.thinking605.setToolTip('控制当前普通对话的模型原生推理强度');self.thinking605.clicked.connect(self.open_thinking605);row.addWidget(self.thinking605)
        self.model_label=QPushButton('模型 ▾'); self.model_label.setObjectName('chip'); self.model_label.clicked.connect(self.open_model_menu); row.addWidget(self.model_label)
        self.send=QPushButton(); self.send.setAccessibleName('发送任务'); self.send.setIcon(line_icon('send','white',20)); self.send.setIconSize(QSize(20,20)); self.send.setObjectName('sendCircle'); self.send.setFixedSize(36,36); self.send.setToolTip('发送 (Ctrl+Enter)'); self.send.clicked.connect(self.send_message); row.addWidget(self.send); comp.addLayout(row)
        self.send_shortcut=QShortcut(QKeySequence('Ctrl+Return'),self.input); self.send_shortcut.setContext(Qt.ShortcutContext.WidgetShortcut); self.send_shortcut.activated.connect(self.send_message)
        composer_group=QWidget(); composer_group.setMaximumWidth(800); cg=QVBoxLayout(composer_group); cg.setContentsMargins(0,0,0,0); cg.setSpacing(0); cg.addWidget(composer)
        foot=QFrame(); foot.setObjectName('composerFoot'); fl=QHBoxLayout(foot); fl.setContentsMargins(10,4,12,6); fl.setSpacing(4)
        self.workspace.footer(fl); self.project_tools.footer(fl); fl.addStretch(1)
        self.continue605=QPushButton('继续生成');self.continue605.setObjectName('continue605');self.continue605.clicked.connect(self.resume605);fl.addWidget(self.continue605);self.continue605.hide()
        hint=QLabel('云端执行'); hint.setObjectName('muted'); fl.addWidget(hint); cg.addWidget(foot)
        center=QHBoxLayout(); center.addStretch(1); center.addWidget(composer_group,10); center.addStretch(1); content.addLayout(center)
        self.suggestions=QWidget(); self.suggestions.setMaximumWidth(800); suggestions=QVBoxLayout(self.suggestions); suggestions.setContentsMargins(0,20,0,0); suggestions.setSpacing(9)
        for text in ['整理资料并生成研究报告','设计一个基于 PyTorch 的实验方案','制定 Python 项目测试计划','优化一段英文论文的学术表达']:
            b=QPushButton(text+'  ↗'); b.setObjectName('quickTask'); b.clicked.connect(lambda checked=False,t=text:self.input.setPlainText(t)); suggestions.addWidget(b,alignment=Qt.AlignmentFlag.AlignLeft)
        srow=QHBoxLayout(); srow.addStretch(1); srow.addWidget(self.suggestions,10); srow.addStretch(1); content.addLayout(srow)
        self.workspace.chat_actions(content)
        self.home_spacer=QWidget(); self.home_spacer.setStyleSheet('background:transparent'); content.addWidget(self.home_spacer,3)
        self.detail=QLabel('内容由 AI 生成，请核实重要信息'); self.detail.setObjectName('muted'); self.detail.setAlignment(Qt.AlignmentFlag.AlignCenter); content.addWidget(self.detail)
        self.task_tabs.addTab(body,'对话')
        task_page=QWidget(); task_layout=QVBoxLayout(task_page); task_layout.setContentsMargins(28,22,28,18); task_layout.setSpacing(10)
        top=QHBoxLayout(); title=QLabel('协作任务'); title.setObjectName('sectionTitle'); top.addWidget(title); top.addStretch(1); self.button(top,'历史任务',self.recent_tasks); self.button(top,'返回对话',self.return_chat); task_layout.addLayout(top)
        self.task_subject=QLabel('等待任务提交'); self.task_subject.setTextFormat(Qt.TextFormat.PlainText); self.task_subject.setObjectName('cardTitle'); self.task_subject.setWordWrap(True); self.task_subject.setMaximumHeight(52); task_layout.addWidget(self.task_subject)
        self.task_summary=QLabel('尚未选择任务'); self.task_summary.setObjectName('muted'); task_layout.addWidget(self.task_summary)
        bar=QHBoxLayout(); self.button(bar,'高级任务设置',lambda:self.advanced_panel.setVisible(not self.advanced_panel.isVisible())); bar.addStretch(1); self.task_cancel=self.button(bar,'取消任务',self.cancel_task); task_layout.addLayout(bar)
        self.advanced_panel=QFrame(); self.advanced_panel.setObjectName('card'); advanced=QVBoxLayout(self.advanced_panel); advanced.setContentsMargins(13,11,13,11)
        info=QLabel('云端协作任务 · 已授权工作区 / 飞书可启用按需工具'); info.setWordWrap(True); info.setObjectName('muted'); advanced.addWidget(info)
        self.task_input=QPlainTextEdit(); self.task_input.setPlaceholderText('描述交给专家团的任务'); self.task_input.setMaximumHeight(98); advanced.addWidget(self.task_input)
        controls=QHBoxLayout(); self.task_team=QComboBox(); self.task_team.addItem('自动团队编排',None); controls.addWidget(self.task_team,2)
        self.task_skill=QComboBox(); self.task_skill.addItem('不指定技能',None); controls.addWidget(self.task_skill,1); self.button(controls,'刷新能力',self.load_features)
        self.task_submit=QPushButton('提交任务'); self.task_submit.setObjectName('primary'); self.task_submit.clicked.connect(self.submit_task); controls.addWidget(self.task_submit); advanced.addLayout(controls)
        self.task_library=QLineEdit(); self.task_library.setPlaceholderText('可选：资料库检索关键词（显式授权）'); advanced.addWidget(self.task_library)
        task_row=QHBoxLayout(); self.task_id_input=QLineEdit(); self.task_id_input.setPlaceholderText('已有任务 ID'); task_row.addWidget(self.task_id_input,1)
        self.task_refresh=self.button(task_row,'查询',self.query_task); self.task_recent=self.button(task_row,'最近任务',self.recent_tasks); advanced.addLayout(task_row); task_layout.addWidget(self.advanced_panel); self.advanced_panel.hide()
        split=QSplitter(Qt.Orientation.Horizontal); split.setChildrenCollapsible(False)
        result_card=QFrame(); result_card.setObjectName('card'); rv=QVBoxLayout(result_card); h=QLabel('执行结果'); h.setObjectName('cardTitle'); rv.addWidget(h); self.task_output=MarkdownView(); self.task_output.setObjectName('conversation'); rv.addWidget(self.task_output,1); split.addWidget(result_card)
        details_card=QFrame(); details_card.setObjectName('card'); details_card.setMinimumWidth(245); dv=QVBoxLayout(details_card); h=QLabel('协作步骤'); h.setObjectName('cardTitle'); dv.addWidget(h); self.step_list=QListWidget(); self.step_list.setObjectName('recent'); self.step_list.setMinimumHeight(100); dv.addWidget(self.step_list,2)
        self.step_detail=MarkdownView(); self.step_detail.setObjectName('conversation'); dv.addWidget(self.step_detail,3); self.step_list.currentItemChanged.connect(self.show_step_detail); split.addWidget(details_card); split.setStretchFactor(0,3); split.setStretchFactor(1,2); task_layout.addWidget(split,1)
        self.workspace.task_actions(task_layout)
        self.project_tools.actions(task_layout)
        self.task_tabs.addTab(task_page,'团队协作')
        local_page=QWidget(); local_layout=QVBoxLayout(local_page); local_layout.setContentsMargins(26,20,26,18)
        top=QHBoxLayout(); title=QLabel('本地工具'); title.setObjectName('sectionTitle'); top.addWidget(title); top.addStretch(1); self.button(top,'返回对话',self.return_chat); local_layout.addLayout(top)
        local_info=QLabel('仅支持单次授权读取 UTF-8 文本（最大 64 KiB）。确认后通过临时设备 WebSocket 返回当前账号的 Brain，不调用模型。离线演示不上传。'); local_info.setWordWrap(True); local_layout.addWidget(local_info)
        self.local_read=self.button(local_layout,'选择文本文件并联调',self.read_local); self.local_read.setObjectName('primary'); self.local_output=QPlainTextEdit(); self.local_output.setReadOnly(True); local_layout.addWidget(self.local_output,1)
        self.task_tabs.addTab(local_page,'本地工具')
        self.build_feature_pages(); self.pages.addWidget(self.chat_page)

    def update_home_highlight(self,index):
        self.new.setProperty('active',index==0); self.new.style().unpolish(self.new); self.new.style().polish(self.new)

    def clear_navigation(self):
        self.nav.blockSignals(True); self.nav.setCurrentRow(-1); self.nav.blockSignals(False)

    def return_chat(self):
        self.clear_navigation(); self.work_pages.setCurrentIndex(0); self.task_tabs.setCurrentIndex(0);self.repaint_recent()

    def open_new_task(self):
        if self.busy or not self.logged_in:return
        self.return_chat(); self.start_draft()

    def open_team_task(self):
        self.clear_navigation(); self.work_pages.setCurrentIndex(0); self.task_tabs.setCurrentIndex(1)
        self.advanced_panel.show()
        selected=self._chosen_expert
        if selected and selected['kind']=='team':
            idx=self.task_team.findData(selected['id'])
            self.task_team.setCurrentIndex(idx)
            self.task_team.setProperty('staleSelection',selected['id'] if idx<0 else None)
        skill=getattr(self,'_composer_skill',None)
        if skill:
            idx=self.task_skill.findData(skill['id']); self.task_skill.setCurrentIndex(idx); self.task_skill.setProperty('staleSelection',skill['id'] if idx<0 else None)
        query=getattr(self,'_composer_query',None)
        if query:self.task_library.setText(query)
        text=self.input.toPlainText().strip()
        if text and not self.task_active:self.task_input.setPlainText(text)
        if self.logged_in and not self.busy:self.load_features()

    def open_local_tools(self):
        self.clear_navigation(); self.work_pages.setCurrentIndex(0); self.task_tabs.setCurrentIndex(2)

    def select_navigation(self,row):
        if self.nav.currentRow()==row:self.navigate(row)
        else:self.nav.setCurrentRow(row)

    def navigate(self,row):
        if row < 0:return
        self.work_pages.setCurrentIndex(row+1)
        if row in (1,2,3) and self.logged_in and not self.busy:self.load_features()

    def open_library(self):
        self.select_navigation(3)

    def open_profile(self):
        self.clear_navigation(); self.work_pages.setCurrentIndex(6)

    def open_my_experts(self):
        self.expert_stack.setCurrentIndex(1)

    def open_model_menu(self, manage=False):
        if not self.logged_in or self.busy or getattr(self.client.api,'is_demo',False):return
        self.submit('rc2_models_manage' if manage else 'rc2_models',lambda:self.client.api._request('GET','/api/v060/models'),'正在读取模型…')

    def refresh_model600(self):
        if self.logged_in and not self.busy and not getattr(self.client.api,'is_demo',False):
            self.submit('rc2_model_selected',lambda:self.client.api._request('GET','/api/v060/models'),'正在同步模型…')

    def choose_model600(self, ident):
        self.submit('rc2_model_selected',lambda:(self.client.api._request('PUT','/api/v060/models',json={'mode':ident}),self.client.api._request('GET','/api/v060/models'))[1],'正在切换模型…')

    def display_model600(self, data):
        selected=data.get('selection','auto'); items={x['id']:x for x in data.get('items',[])}
        self.model_label.setText(('自动推荐' if selected=='auto' else items.get(selected,{}).get('model',selected))+' ▾')
        current=items.get(data.get('default','qwen') if selected=='auto' else selected,{})
        self._levels605=current.get('thinking_levels',[])
        if self._effort605 not in self._levels605:self._effort605=None
        self.update_thinking605()

    def update_thinking605(self):
        names={None:'模型默认','none':'快速回答','low':'轻度思考','high':'深度思考','xhigh':'超深度思考'}
        self.thinking605.setText(names[self._effort605]+' ▾');self.thinking605.setProperty('active',self._effort605 in ('low','high','xhigh'));self.thinking605.style().unpolish(self.thinking605);self.thinking605.style().polish(self.thinking605)

    def set_thinking605(self,value):
        if value is None or value in self._levels605:self._effort605=value;self.update_thinking605()

    def open_thinking605(self):
        if self.busy or not self.logged_in:return
        menu=QMenu(self);menu.setMinimumWidth(260);menu.addSection('思考模式')
        for value,label in [(None,'模型默认 · 供应商设置'),('none','快速回答 · 不开启思考'),('low','轻度思考 · 日常问题'),('high','深度思考 · 复杂分析'),('xhigh','超深度思考 · 高难度任务')]:
            action=menu.addAction(label);action.setCheckable(True);action.setChecked(value==self._effort605);action.setEnabled(value is None or value in self._levels605);action.triggered.connect(lambda checked=False,v=value:self.set_thinking605(v))
        menu.addSeparator();menu.addAction('思考强度仅用于普通对话').setEnabled(False)
        menu.ensurePolished();menu.exec(self.thinking605.mapToGlobal(QPoint(self.thinking605.width()-menu.sizeHint().width(),-menu.sizeHint().height())))

    def resume605(self):
        if self.busy or not self.session_id:return
        if self.input.toPlainText().strip():
            self.statusBar().showMessage('输入框已有草稿，请先发送或清空，再继续上一条回答。');return
        self.input.setPlainText('请从上一条未完成的回答末尾继续，保持上下文与格式一致，不要重复已生成内容。');self.send_message()

    def update_continue605(self):
        last=self._messages[-1] if self._messages else {}
        self.continue605.setVisible(last.get('role')=='assistant' and last.get('finish_reason') in ('length','interrupted','cancelled') and bool(last.get('content')))

    def show_model_menu600(self,data,manage=False):
        self.display_model600(data)
        if manage:
            self.submit('rc2_admin_read',lambda:self.client.api._request('GET','/api/v060/model-config'),'正在读取个人模型配置…');return
        menu=QMenu(self)
        menu.setMinimumWidth(275)
        for ident,label in [('auto','自动推荐')]+[(x['id'],x['model']) for x in data.get('items',[])]:
            a=menu.addAction(label);a.setCheckable(True);a.setChecked(ident==data.get('selection'));a.triggered.connect(lambda checked=False,i=ident:self.choose_model600(i))
        menu.addSeparator();menu.addAction('测试当前模型',lambda:self.probe_model600(data.get('default','qwen') if data.get('selection','auto')=='auto' else data['selection']));menu.addAction('配置自定义模型',lambda:self.open_model_menu(True))
        menu.ensurePolished();menu.exec(self.model_label.mapToGlobal(QPoint(self.model_label.width()-menu.sizeHint().width(),-menu.sizeHint().height())))

    def probe_model600(self,ident):
        self.submit('rc2_model_probe',lambda:self.client.api._request('POST','/api/v060/models/'+ident+'/probe'),'正在测试模型连接…')

    def open_model_config600(self,data):
        from .model_ui600 import edit_config
        config=edit_config(self,data)
        if config is not None:self.submit('rc2_admin_saved',lambda:self.client.api._request('PUT','/api/v060/model-config',json=config),'正在验证并保存模型配置…')

    def open_studio600(self):
        if not self.logged_in or not self.client.api or getattr(self.client.api,'is_demo',False):
            self.statusBar().showMessage('请先连接云端 Tongyu 账号。');return
        base=str(self.client.api.http.base_url).rstrip('/')
        QDesktopServices.openUrl(QUrl(base+'/studio600'))

    def show_discover_menu(self):
        menu=QMenu(self)
        menu.addAction('项目任务 / 团队协作',self.open_team_task)
        menu.addAction('个人资料库',self.open_library)
        menu.addAction('本地工具',self.open_local_tools)
        menu.addAction('技能中心',lambda:self.open_capability_market('skill'))
        menu.addAction('模型管理',lambda:self.open_model_menu(True))
        menu.addAction('工作流中心',self.open_studio600)
        menu.addSeparator()
        for label in ['我的邮箱（待接入）','云文档（待接入）','自定义菜单（待接入）']:
            menu.addAction(label).setEnabled(False)
        menu.exec(self.discover_button.mapToGlobal(self.discover_button.rect().topRight()))

    def set_home(self,home):
        self.home_panel.setVisible(home); self.output.setVisible(not home); self.heading.setVisible(not home)
        self.suggestions.setVisible(home); self.home_spacer.setVisible(home)

    def render_conversation(self):
        parts=[]
        for msg in self._messages:
            who='你' if msg['role']=='user' else 'Tongyu'
            # Message content remains untrusted Markdown. No resource or link execution.
            content=msg['content']
            if msg['role']=='user' and content.endswith('[/Tongyu local workspace]') and '\n\n[Tongyu local workspace]\n' in content:
                content=content.split('\n\n[Tongyu local workspace]\n',1)[0]+'\n\n> 已发送本次授权的工作区文本（随云端会话保存）。'
            if msg.get('finish_reason') in ('length','interrupted','cancelled'):
                reasons={'length':'达到模型原生输出上限','interrupted':'生成连接中断','cancelled':'生成已中止'}
                content+='\n\n> '+reasons[msg['finish_reason']]+' · 已保留部分回答，可继续生成。'
            parts.append('### '+who+'\n\n'+content)
        self.output.render('\n\n---\n\n'.join(parts),follow=True)

    def assistant_send(self):
        text=self.assistant_input.toPlainText().strip()
        if not text or self.busy:return
        self.assistant_input.clear(); self.open_new_task(); self.input.setPlainText(text); self.send_message()

    def feature_page(self,title,description):
        page=QWidget(); layout=QVBoxLayout(page); layout.setContentsMargins(28,24,28,18)
        h=QLabel(title); h.setObjectName('sectionTitle'); layout.addWidget(h)
        d=QLabel(description); d.setWordWrap(True); d.setObjectName('muted'); layout.addWidget(d)
        self.work_pages.addWidget(page); return layout

    def button(self,layout,title,callback):
        b=QPushButton(title); b.clicked.connect(callback); layout.addWidget(b); return b

    def build_feature_pages(self):
        # 1. Assistant is the local/remote interaction entry, not the employee registry.
        l=self.feature_page('本地助理','当前设备 · 通过 Tongyu Brain 完成对话。微信、企业微信和飞书远程通道尚未接入。')
        bar=QHBoxLayout(); self.button(bar,'本地工具与设备联调',self.open_local_tools).setObjectName('flat'); bar.addStretch(1); l.addLayout(bar)
        l.addStretch(1)
        assistant_card=QFrame(); assistant_card.setObjectName('composer'); assistant_card.setMaximumWidth(800); assistant_card.setMinimumWidth(560); assistant_card.setSizePolicy(QSizePolicy.Policy.Expanding,QSizePolicy.Policy.Preferred); al=QVBoxLayout(assistant_card); al.setContentsMargins(14,10,14,10)
        self.assistant_input=QPlainTextEdit(); self.assistant_input.setPlaceholderText('今天帮你做些什么？'); self.assistant_input.setFixedHeight(108); al.addWidget(self.assistant_input)
        r=QHBoxLayout(); self.button(r,'默认权限',self.show_permission_info).setObjectName('flat'); r.addStretch(1); b=self.button(r,'发送',self.assistant_send); b.setObjectName('primary'); al.addLayout(r); l.addWidget(assistant_card,alignment=Qt.AlignmentFlag.AlignHCenter)
        # Public expert cards are the primary entry; internal agents remain separate.
        l=self.feature_page('专家 · 技能 · 连接器','选择专业专家，与云端数字员工协作。')
        # Match the reference: the three primary tabs form the page heading.
        l.itemAt(0).widget().hide(); l.itemAt(1).widget().hide()
        self.capability_tabs=QTabWidget(); self.capability_tabs.setIconSize(QSize(21,21));self.capability_tabs.tabBar().setStyleSheet('QTabBar::tab{font-size:18px;padding:10px 15px;border:0;} QTabBar::tab:selected{font-weight:700;color:#153648;border:0;}'); l.addWidget(self.capability_tabs,1)
        page=QWidget(); v=QVBoxLayout(page); v.setContentsMargins(0,8,0,0); v.setSpacing(10)
        tool_panel=QWidget(); tools=QHBoxLayout(tool_panel); tools.setContentsMargins(0,0,0,0); tools.setSpacing(7)
        self.expert_search=QLineEdit(); self.expert_search.setPlaceholderText('搜索专家'); self.expert_search.setFixedWidth(180); tools.addWidget(self.expert_search); self.button(tools,'我的专家',self.open_my_experts); self.button(tools,'刷新',self.load_features)
        self.capability_tabs.setCornerWidget(tool_panel,Qt.Corner.TopRightCorner)
        self.capability_tabs.currentChanged.connect(lambda index:tool_panel.setVisible(index==0))
        
        self.expert_stack=QStackedWidget();v.addWidget(self.expert_stack,1)
        market_page=QWidget();v=QVBoxLayout(market_page);v.setContentsMargins(0,0,0,0);self.expert_stack.addWidget(market_page)
        hero=QWidget(); hero_layout=QVBoxLayout(hero); hero_layout.setContentsMargins(0,0,0,0); hero_layout.addLayout(hero_cards(self,line_icon)); v.addWidget(hero)
        self.expert_tabs=QTabWidget(); v.addWidget(self.expert_tabs,1)
        self.expert_tabs.currentChanged.connect(lambda index:hero.setVisible(index in (0,1)))
        w=QWidget(); vl=QVBoxLayout(w); vl.setContentsMargins(0,6,0,0); vl.setSpacing(8)
        filters=QHBoxLayout(); self.market_filters=[]
        for name in ['全部','科研学习','技术工程','协同办公','数据分析','运维管理','综合事务']:
            b=QPushButton(name); b.setObjectName('chip'); b.setCheckable(True); b.setChecked(name=='全部'); b.clicked.connect(lambda checked=False,n=name:self.change_market_category(n)); self.market_filters.append((name,b)); filters.addWidget(b)
        filters.addStretch(1); expert_sort=QComboBox(); expert_sort.addItems(['综合','名称','目录版本']); filters.addWidget(expert_sort); vl.addLayout(filters)
        self.expert_list=MarketGrid(self.select_public_profile,self.show_profile_details); vl.addWidget(self.expert_list,1); self.expert_tabs.addTab(w,'专家'); expert_sort.currentTextChanged.connect(self.expert_list.set_sort)
        self.team_list=MarketGrid(self.select_public_profile,self.show_profile_details); self.expert_tabs.addTab(self.team_list,'专家团'); self.expert_tabs.setStyleSheet('QTabBar::tab{font-size:15px;padding:10px 14px;} QTabBar::tab:selected{border-bottom:0;color:#17394b;font-weight:700;}')
        w=QWidget(); vl=QVBoxLayout(w); vl.setContentsMargins(0,8,0,0); self.employee_list=CardList(); vl.addWidget(self.employee_list,1)
        self.employee_list.currentItemChanged.connect(self.show_employee)
        self.employee_name=QLineEdit(); self.employee_name.setPlaceholderText('私人专家名称'); vl.addWidget(self.employee_name)
        self.employee_prompt=QPlainTextEdit(); self.employee_prompt.setPlaceholderText('岗位、职责、提示词'); self.employee_prompt.setMaximumHeight(90); vl.addWidget(self.employee_prompt)
        self.employee_enabled=QCheckBox('启用此专家'); self.employee_enabled.setChecked(True); vl.addWidget(self.employee_enabled)
        r=QHBoxLayout(); self.button(r,'创建私人专家',lambda:self.save_employee(True)); self.button(r,'保存选中专家',lambda:self.save_employee(False)); vl.addLayout(r)
        self.employee_instruction=QLineEdit(); self.employee_instruction.setPlaceholderText('交给选中的专家执行的任务'); vl.addWidget(self.employee_instruction)
        self.button(vl,'交给该专家执行',self.run_employee).setObjectName('primary'); self.button(vl,'返回专家市场',lambda:self.expert_stack.setCurrentIndex(0));self.expert_stack.addWidget(w)
        self.basic_list=MarketGrid(self.select_public_profile,self.show_profile_details); self.basic_list.setParent(page);self.basic_list.hide()
        self.expert_search.textChanged.connect(self.filter_experts); self.capability_tabs.addTab(page,'专家')
        query=QLineEdit(); query.setPlaceholderText('搜索技能'); self.skill_list_search=query
        self.skill_list=SkillMarket(self,line_icon,query); self.skill_page=QWidget();skill_layout=QVBoxLayout(self.skill_page);skill_layout.setContentsMargins(0,8,0,0);skill_layout.addWidget(self.skill_list,1);self.capability_tabs.addTab(self.skill_page,'技能')
        w=QWidget();vl=QVBoxLayout(w);vl.setContentsMargins(0,8,0,0);vl.setSpacing(12)
        r=QHBoxLayout();title=QLabel('连接器');title.setObjectName('sectionTitle');r.addWidget(title);r.addStretch(1)
        self.connector_list_search=QLineEdit();self.connector_list_search.setPlaceholderText('搜索连接器');self.connector_list_search.setMaximumWidth(300);r.addWidget(self.connector_list_search,1);self.button(r,'刷新',self.load_features);vl.addLayout(r)
        hint=QLabel('连接你的工作应用，在任务中调用已授权的能力。');hint.setObjectName('muted');vl.addWidget(hint)
        self.connector_list=ConnectorGrid(self.connector_action)
        self.connector_filters=[];filters=QHBoxLayout();filters.setSpacing(9)
        for cat in ('全部','办公协同','知识管理','开发工具','科研工具','扩展能力','已连接'):
            button=QPushButton(cat);button.setObjectName('chip');button.setCheckable(True);button.setChecked(cat=='全部');button.clicked.connect(lambda checked=False,c=cat:self.change_connector_category(c));self.connector_filters.append((cat,button));filters.addWidget(button)
        filters.addStretch(1);vl.addLayout(filters);vl.addWidget(self.connector_list,1);self.connector_list_search.textChanged.connect(self.connector_list.filter_text);self.capability_tabs.addTab(w,'连接器');
        for i,key in enumerate(('expert','skill','connector')):self.capability_tabs.setTabIcon(i,line_icon(key,size=21))
        # 3. Schedule list + explicit create form + templates.
        l=self.feature_page('定时任务','当前支持服务端持久化的一次性任务；周期任务待接入。')
        r=QHBoxLayout(); r.addStretch(1); self.button(r,'刷新',self.load_features); self.button(r,'＋ 新建',self.toggle_schedule).setObjectName('primary'); l.addLayout(r)
        self.schedule_empty=QLabel('◷\n暂无定时任务'); self.schedule_empty.setAlignment(Qt.AlignmentFlag.AlignCenter); self.schedule_empty.setMinimumHeight(120); self.schedule_empty.setObjectName('muted'); l.addWidget(self.schedule_empty,1)
        self.schedule_list=QListWidget(); l.addWidget(self.schedule_list,1); self.schedule_list.hide()
        r=QHBoxLayout(); self.button(r,'取消待运行项',self.cancel_schedule); self.button(r,'查看关联任务',self.open_scheduled_task); l.addLayout(r)
        self.schedule_editor=QFrame(); self.schedule_editor.setObjectName('card'); editor=QVBoxLayout(self.schedule_editor)
        self.schedule_instruction=QLineEdit(); self.schedule_instruction.setPlaceholderText('任务指令'); editor.addWidget(self.schedule_instruction)
        r=QHBoxLayout(); self.schedule_agent=QComboBox(); self.schedule_agent.addItem('自动团队编排',None); r.addWidget(self.schedule_agent,1)
        self.schedule_team=QComboBox(); self.schedule_team.addItem('不指定专家团',None); r.addWidget(self.schedule_team,1)
        self.schedule_delay=QSpinBox(); self.schedule_delay.setRange(1,2592000); self.schedule_delay.setValue(60); self.schedule_delay.setSuffix(' 秒后'); r.addWidget(self.schedule_delay); editor.addLayout(r)
        self.button(editor,'创建一次性任务',self.add_schedule).setObjectName('primary'); l.addWidget(self.schedule_editor); self.schedule_editor.hide()
        label=QLabel('试试这些常用任务'); label.setObjectName('cardTitle'); l.addWidget(label)
        grid=QGridLayout(); grid.setSpacing(9)
        for i,(title,text) in enumerate([('科研计划','制定一份下阶段科研实验计划。'),('工作周报提纲','生成一份工作周报的结构和待补充清单。'),('代码审核清单','整理 Python 项目的代码审核检查清单。'),('学习计划','制定一次 30 分钟的深度学习学习计划。'),('文档提纲','生成项目建议书的内容提纲。'),('任务复盘','给出一次任务复盘的评价维度和模板。')]):
            btn=QPushButton(title+'\n'+text); btn.setObjectName('quickTask'); btn.setMinimumHeight(64); btn.clicked.connect(lambda checked=False,t=text:self.fill_schedule_template(t)); grid.addWidget(btn,i//2,i%2)
        l.addLayout(grid)
        # 4. Library: second navigation, personal notes only. No fictional shared data.
        l=self.feature_page('资料库','个人资料由当前 Tongyu 账号独立存储，支持 UTF-8 文本和关键词检索。')
        area=QHBoxLayout(); left=QFrame(); left.setObjectName('banner'); left.setFixedWidth(175); lv=QVBoxLayout(left); lv.setContentsMargins(9,12,9,12)
        self.library_new=self.button(lv,'＋ 新建',self.library_new_menu); self.library_new.setObjectName('navAction')
        self.button(lv,'◷ 最近 / 我的资料',self.show_personal_library).setObjectName('navAction')
        self.button(lv,'▱ 本地产物',self.show_local_artifacts).setObjectName('navAction')
        self.button(lv,'↑ 上传和导入',self.import_note).setObjectName('navAction')
        tip=QLabel('团队空间\n授权共享功能待接入'); tip.setWordWrap(True); tip.setObjectName('muted'); lv.addWidget(tip); lv.addStretch(1); area.addWidget(left)
        self.library_pages=QStackedWidget(); area.addWidget(self.library_pages,1)
        w=QWidget(); v=QVBoxLayout(w); v.setContentsMargins(6,0,0,0); title=QLabel('最近资料'); title.setObjectName('sectionTitle'); v.addWidget(title)
        r=QHBoxLayout(); self.note_query=QLineEdit(); self.note_query.setPlaceholderText('搜索标题或内容'); self.note_query.returnPressed.connect(self.load_features); r.addWidget(self.note_query,1); self.button(r,'搜索',self.load_features); v.addLayout(r)
        self.note_list=QListWidget(); v.addWidget(self.note_list,1); self.note_list.itemDoubleClicked.connect(lambda _:self.view_note()); self.button(v,'查看选中资料',self.view_note)
        self.note_title=QLineEdit(); self.note_title.setPlaceholderText('标题'); v.addWidget(self.note_title)
        self.note_content=QPlainTextEdit(); self.note_content.setPlaceholderText('文本或 Markdown 内容'); v.addWidget(self.note_content,1)
        r=QHBoxLayout(); self.button(r,'保存为新资料',self.add_note).setObjectName('primary'); self.button(r,'导入本地文本',self.import_note); v.addLayout(r); self.library_pages.addWidget(w)
        w=QWidget(); v=QVBoxLayout(w); msg=QLabel('本地产物\n当前版本仅支持授权文本读取，尚不支持自动生成 Office 文件。'); msg.setWordWrap(True); v.addWidget(msg); self.button(v,'打开本地工具',self.open_local_tools); v.addStretch(1); self.library_pages.addWidget(w); l.addLayout(area,1)
        # 5. Kept for index compatibility; Discover is a side popup, not another catalog.
        l=self.feature_page('发现','通过左侧发现菜单进入项目任务、个人资料或本地工具。'); self.button(l,'项目任务',self.open_team_task); self.button(l,'个人资料库',self.open_library); l.addStretch(1)
        # 6. Profile.
        l=self.feature_page('个人设置 · 记忆与数据','导出当前账号的交互、任务计划、员工步骤及执行轨迹。仅限授权个人使用；模型未开放的内部推理不会被伪造。')
        self.button(l,'模型管理',lambda:self.open_model_menu(True))
        self.button(l,'导出个人数据（JSONL）',self.export_personal).setObjectName('primary')
        l.addWidget(QLabel('账号与设备')); self.disconnect_button=self.button(l,'断开连接',self.disconnect); self.logout_button=self.button(l,'退出登录',self.logout); l.addStretch(1)
        # Skills remain a separate primary market tab.

    def toggle_schedule(self):
        self.schedule_editor.setVisible(not self.schedule_editor.isVisible())
        if self.schedule_editor.isVisible():self.schedule_instruction.setFocus()

    def fill_schedule_template(self,text):
        self.schedule_editor.show(); self.schedule_instruction.setText(text); self.schedule_instruction.setFocus()

    def show_personal_library(self):
        self.library_pages.setCurrentIndex(0)

    def show_local_artifacts(self):
        self.library_pages.setCurrentIndex(1)

    def library_new_menu(self):
        menu=QMenu(self); menu.addAction('Markdown / 文本文档',self.new_note_draft); menu.addAction('上传和导入文本',self.import_note)
        for name in ['Word 文档（待接入）','Excel 表格（待接入）','PPT 幻灯片（待接入）','团队空间（待接入）']:
            menu.addAction(name).setEnabled(False)
        menu.exec(self.library_new.mapToGlobal(self.library_new.rect().bottomLeft()))

    def new_note_draft(self):
        self.show_personal_library(); self.note_title.clear(); self.note_content.clear(); self.note_title.setFocus()

    def open_studio(self):
        api=self.client.api
        if not self.logged_in or api is None or getattr(api,'is_demo',False):
            return
        # Browser must authenticate independently; do not pass a token in the URL.
        http=getattr(api,'http',None)
        if http is None:
            self.statusBar().showMessage('当前连接不支持 Studio。');return
        url=QUrl(str(http.base_url).rstrip('/')+'/studio')
        if not QDesktopServices.openUrl(url):
            self.statusBar().showMessage('无法打开浏览器，请手动访问 Brain 的 /studio。')

    def filter_experts(self,text):
        for ls in (self.expert_list,self.team_list,self.basic_list,self.employee_list):ls.filter_text(text)

    def change_market_category(self,name):
        for label,b in self.market_filters:b.setChecked(label==name)
        self.expert_list.set_category(name)

    def show_permission_info(self):
        QMessageBox.information(self,'权限','当前版本的专家协作在云端完成文本任务。不会自动执行本地命令。需要本地文件内容时请通过资料库或本地工具明确授权。')

    def open_task_history(self):
        if self.busy or not self.logged_in:return
        self.clear_navigation(); self.work_pages.setCurrentIndex(0); self.task_tabs.setCurrentIndex(1)
        if self._monitor_id:self.task_id_input.setText(self._monitor_id);self.query_task()
        else:self.recent_tasks()

    def show_profile_details(self,p):
        current=self._catalog_profiles.get((p.get('kind'),p.get('id')))
        if not current:return
        team=current['kind']=='team'
        desc=MARKET_TEXT.get(current['id'],('','','','多智能体协作' if team else '基础专业岗位'))[3]
        info=desc
        if team:
            info+='\n\n候选岗位：\n'+'\n'.join('• '+self._agent_names.get(a,a) for a in current.get('members',[]))+'\n\n实际执行岗位及依赖关系由 Brain 动态规划。'
        else:info+='\n\n'+str(current.get('prompt',''))
        box=QMessageBox(self); box.setWindowTitle(str(current['name'])); box.setTextFormat(Qt.TextFormat.PlainText); box.setText(info); use=box.addButton('立即使用',QMessageBox.ButtonRole.AcceptRole); box.addButton('关闭',QMessageBox.ButtonRole.RejectRole)
        copy=None
        if not team:copy=box.addButton('复制为我的专家',QMessageBox.ButtonRole.ActionRole)
        box.exec()
        if box.clickedButton()==use:self.select_public_profile(current)
        elif copy is not None and box.clickedButton()==copy:self.copy_basic_expert(current)

    def make_context_chip(self, remove, tooltip):
        box=QFrame(); box.setObjectName('contextChip'); layout=QHBoxLayout(box); layout.setContentsMargins(8,1,4,1); layout.setSpacing(3)
        label=QLabel(); label.setTextFormat(Qt.TextFormat.PlainText); layout.addWidget(label)
        x=QPushButton(); x.setObjectName('chipRemove'); x.setIcon(line_icon('close',size=15)); x.setIconSize(QSize(15,15)); x.setFixedSize(20,20); x.setAccessibleName(tooltip); x.setToolTip(tooltip); x.clicked.connect(remove); layout.addWidget(x)
        return box,label,x

    def set_composer_expanded(self, value):
        self.composer_plus.setProperty('expanded',value); self.composer_plus.setIcon(line_icon('close' if value else 'plus',size=21)); self.composer_plus.style().unpolish(self.composer_plus); self.composer_plus.style().polish(self.composer_plus)

    def cache_composer_catalog(self, agents, caps):
        self._catalog_profiles,self._composer_skills,self._composer_connectors=composer_catalog(agents,caps)
        self._agent_names={a['id']:a['name'] for a in agents}
        self._composer_catalog_at=time.monotonic(); self.update_expert_chip()

    def open_composer_menu(self, force=False, category=None):
        if self.busy or not self.logged_in:return
        popup=self._composer_popup
        if popup is not None:
            was_visible=popup.isVisible(); popup.close()
            if was_visible and not force:return
        if force or self._composer_catalog_at is None or time.monotonic()-self._composer_catalog_at>60:
            self._composer_pending_category=category
            api=self.client.api
            self.submit('composer_catalog',lambda:(api.agents(),api.capabilities()),'正在加载专家与技能…'); return
        self.show_composer_popup(category)

    def show_composer_popup(self, category=None):
        if not self.logged_in or self.busy or self.work_pages.currentIndex()!=0 or self.task_tabs.currentIndex()!=0:return
        if self._composer_popup is not None:self._composer_popup.close()
        popup=ComposerPopup(self,self.composer_plus); self._composer_popup=popup
        popup.destroyed.connect(lambda *_,p=popup:self.forget_composer_popup(p))
        self.set_composer_expanded(True); popup.show_at_anchor()
        if category:popup.select_category(category,True)

    def forget_composer_popup(self,popup):
        if self._composer_popup is popup:self._composer_popup=None

    def open_capability_market(self,category):
        self.select_navigation(1)
        self.capability_tabs.setCurrentIndex({'expert':0,'skill':1,'connector':2}.get(category,0))
        if category=='expert':self.expert_stack.setCurrentIndex(0);self.expert_tabs.setCurrentIndex(0)

    def prepare_composer_job(self):
        # A workbench job does not consume the current chat history. Be explicit.
        if self.session_id is None and not self._messages:return True
        if QMessageBox.question(self,'新建专业任务','数字员工任务将独立执行，不会自动读取本会话的历史。保留当前输入并开启新任务？')!=QMessageBox.StandardButton.Yes:return False
        draft=self.input.toPlainText(); workspace=getattr(self,'workspace',None); state=workspace.state() if workspace else None
        selected,skill,query,mode,feishu=self._chosen_expert,self._composer_skill,self._composer_query,self._composer_mode,self.project_tools.feishu
        self.start_draft(); self.input.setPlainText(draft)
        self._chosen_expert,self._composer_skill,self._composer_query,self._composer_mode=selected,skill,query,mode
        self.project_tools.feishu=feishu;self.project_tools.update_attachment()
        if workspace:workspace.restore_state(state)
        return True

    def select_inline_profile(self, profile):
        if self.busy or not self.logged_in:return
        current=self._catalog_profiles.get((profile.get('kind'),profile.get('id')))
        if not current:self.statusBar().showMessage('专家已不可用，请刷新。');return
        if not self.prepare_composer_job():return
        self._composer_mode='chat'; self._chosen_expert={'id':current['id'],'kind':current['kind'],'name':current['name']}
        self.update_expert_chip(); self.input.setFocus()

    def set_composer_mode(self, mode):
        if mode=='auto':
            if not self.prepare_composer_job():return
            self._chosen_expert=None; self._composer_mode='auto'
        else:
            self._chosen_expert=None; self._composer_mode='chat'; self._composer_skill=None; self._composer_query=None
        self.update_expert_chip(); self.input.setFocus()

    def select_composer_skill(self, skill):
        current=self._composer_skills.get(skill['id'])
        if not current:self.statusBar().showMessage('技能已不可用，请刷新。');return
        if not self.prepare_composer_job():return
        self._composer_skill={'id':current['id'],'name':current['name']}; self.update_expert_chip(); self.input.setFocus()

    def clear_composer_skill(self):
        self._composer_skill=None; self.update_expert_chip(); self.input.setFocus()

    def clear_composer_query(self):
        self._composer_query=None; self.update_expert_chip(); self.input.setFocus()

    def clear_composer_options(self):
        self._chosen_expert=None; self._composer_skill=None; self._composer_query=None; self._composer_mode='chat'; self.update_expert_chip()
        if getattr(self,'project_tools',None):self.project_tools.clear_connector()

    def select_composer_connector(self, connector):
        current=self._composer_connectors.get(connector['id'])
        if not current or current.get('status') not in ('available','approval_required'):
            self.statusBar().showMessage('连接器不可用，请刷新。');return
        if current['id']=='feishu.cli':self.project_tools.connect_feishu(use_in_task=True);return
        if current['id']=='workspace.read_text':self.open_local_tools();return
        if current['id'] in ('github','gitlab','arxiv','semantic-scholar','openalex','crossref','huggingface'):
            self.open_studio600();return
        if current['id']!='library.search':return
        value,ok=QInputDialog.getText(self,'授权资料检索','输入检索关键词；本次任务将从当前账号的资料库检索相关文本。',text=self._composer_query or '')
        value=value.strip()
        if not ok or not value:return
        if len(value)>200:QMessageBox.warning(self,'资料检索','关键词最多 200 字符。');return
        if not self.prepare_composer_job():return
        self._composer_query=value; self.update_expert_chip(); self.input.setFocus()

    def apply_composer_choice(self, row):
        if not self.logged_in or self.busy or not row.get('enabled'):return
        key=row['key']
        if key=='profile':self.select_inline_profile(row['payload'])
        elif key=='skill':self.select_composer_skill(row['payload'])
        elif key=='connector':self.select_composer_connector(row['payload'])
        elif key in ('chat','auto'):self.set_composer_mode(key)
        elif key=='advanced':
            if self._chosen_expert and self._chosen_expert['kind']=='agent':
                QMessageBox.information(self,'高级任务设置','当前选择的是单智能体专家，请先移除专家，再进入高级团队设置。');return
            if not self.task_active:
                team=self._chosen_expert['id'] if self._chosen_expert else None
                skill=self._composer_skill['id'] if self._composer_skill else None
                for combo,value in ((self.task_team,team),(self.task_skill,skill)):
                    idx=combo.findData(value); combo.setCurrentIndex(idx); combo.setProperty('staleSelection',value if idx<0 else None)
                self.task_library.setText(self._composer_query or '')
            self.open_team_task()
        elif key=='workspace-file':
            if self.workspace.group:self.workspace.choose_files()
            else:self.workspace.open_popup()
        elif key=='import':self.import_note()
        elif key=='library':self.open_library()

    def select_public_profile(self,profile):
        if not self.logged_in or self.busy:return
        key=(profile.get('kind'),profile.get('id'))
        current=self._catalog_profiles.get(key)
        if not current:
            self.statusBar().showMessage('专家已不可用，请刷新。'); return
        # Preserve an unsent draft and selected skill/context; do not mix an old conversation with a new job.
        if not self.prepare_composer_job():return
        self.return_chat(); self._composer_mode='chat'
        self._chosen_expert={'id':current['id'],'kind':current['kind'],'name':current['name']}
        self.update_expert_chip(); self.input.setFocus()

    def update_expert_chip(self):
        selected=self._chosen_expert
        if selected:
            valid=(selected['kind'],selected['id']) in self._catalog_profiles
            name=selected['name']; self.expert_chip.setToolTip(name)
            self.expert_chip.setText(('多智能体 · ' if selected['kind']=='team' else '专家 · ')+name[:12]+('…' if len(name)>12 else '')+('（已不可用）' if not valid else ''))
        self.expert_chip.setVisible(bool(selected)); self.remove_expert.setVisible(bool(selected)); self.expert_box.setVisible(bool(selected))
        auto=not selected and (self._composer_mode=='auto' or self._composer_skill is not None or bool(self._composer_query))
        self.mode_chip.setText('自动团队协作'); self.mode_box.setVisible(auto)
        skill=self._composer_skill
        if skill:
            name=skill['name']; self.skill_chip.setToolTip(name); self.skill_chip.setText('技能 · '+name[:8]+('…' if len(name)>8 else '')+('（已不可用）' if skill['id'] not in self._composer_skills else ''))
        self.skill_box.setVisible(bool(skill))
        query=self._composer_query
        if query:
            valid=self._composer_connectors.get('library.search',{}).get('status')=='available'
            self.query_chip.setText('资料 · '+query[:10]+('…' if len(query)>10 else '')+('（已不可用）' if not valid else ''))
            self.query_chip.setToolTip(query)
        self.query_box.setVisible(bool(query)); self.selection_strip.setVisible(bool(selected or auto or skill or query or self.project_tools.feishu))

    def clear_expert(self):
        self._chosen_expert=None; self.update_expert_chip(); self.input.setFocus()

    def submit_chosen_expert(self,text):
        selected=self._chosen_expert
        if self.busy or not self.logged_in:return
        options={}; name='自动团队协作'
        if selected:
            current=self._catalog_profiles.get((selected['kind'],selected['id']))
            if not current:
                QMessageBox.warning(self,'专家','所选专家已不可用，请重新选择。不会改为自动编排。');return
            options['team_id' if current['kind']=='team' else 'employee_id']=current['id']; name=current['name']
        skill=self._composer_skill; query=self._composer_query
        if skill:
            if skill['id'] not in self._composer_skills:QMessageBox.warning(self,'技能','所选技能已不可用，请重新选择。');return
            options['skill_id']=skill['id']
        if query:
            if self._composer_connectors.get('library.search',{}).get('status')!='available':QMessageBox.warning(self,'连接器','资料检索不可用，请重新选择。');return
            options['library_query']=query
        if getattr(self,'project_tools',None) and self.project_tools.start(text,options,name):return
        if not options and self._composer_mode!='auto':return
        if self.task_active or self.poll_inflight:
            QMessageBox.information(self,'任务','已有监控中的协作任务，请查看或取消后再提交。');return
        api=self.client.api
        detail=('\n技能：'+skill['name'] if skill else '')+('\n资料检索：'+query if query else '')
        if QMessageBox.question(self,'确认任务','交给「'+name+'」执行？\n当前为云端协作任务。'+detail)!=QMessageBox.StandardButton.Yes:return
        workspace=getattr(self,'workspace',None)
        prepared=workspace.prepare(text) if workspace else (text,None)
        if prepared is None:return
        wire,context=prepared
        if workspace:workspace.begin_job(context)
        self._pending_profile_name=name;self._pending_task_title=text;self._pending_task_source='task'
        self.task_subject.setText(name+' · '+text[:90]); self.task_input.setPlainText(text)
        self.submit('task_submit',lambda:api.create_job(wire,**options),'正在提交专业任务…')
        self.input.clear(); self.clear_composer_options()

    def choose_team(self,aid):
        idx=self.task_team.findData(aid)
        if idx<0:
            self.statusBar().showMessage('专家团未同步，请刷新后重试。');return
        self.clear_navigation(); self.work_pages.setCurrentIndex(0);self.task_tabs.setCurrentIndex(1);self.task_team.setCurrentIndex(idx)
        if getattr(self,'advanced_panel',None) is not None:self.advanced_panel.show()

    @staticmethod
    def item_data(widget):
        item=widget.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    @staticmethod
    def fill_list(widget,items,label):
        selected=Window.item_data(widget); selected_id=selected.get('id') if selected else None
        widget.blockSignals(True); widget.clear(); target=None
        for data in items:
            item=QListWidgetItem(label(data)); item.setData(Qt.ItemDataRole.UserRole,data); widget.addItem(item)
            if selected_id and data.get('id')==selected_id:target=item
        if target:widget.setCurrentItem(target)
        widget.blockSignals(False)

    @staticmethod
    def fill_cards(widget,items,description,meta):
        selected=Window.item_data(widget); selected_id=selected.get('id') if selected else None
        widget.blockSignals(True); widget.clear(); target=None
        for data in items:
            item=widget.add_card(data,data['name'],description(data),meta(data))
            if selected_id and data.get('id')==selected_id:target=item
        if target:widget.setCurrentItem(target)
        widget.blockSignals(False); widget._highlight(target)

    def load_features(self):
        if self.busy or not self.logged_in: return
        query=self.note_query.text().strip()
        def fetch():
            api=self.client.api
            return {'agents':api.agents(),'caps':api.capabilities(),'schedules':api.schedules(),'notes':api.notes(query)}
        self.submit('features',fetch,'正在同步账号内的能力与资料…')

    def render_features(self,result):
        agents=result['agents']; caps=result['caps']; names={a['id']:a['name'] for a in agents}; self._agent_names=names
        self.fill_cards(self.employee_list,[a for a in agents if a.get('scope','private')=='private'],lambda a:a['prompt'],lambda a:'私人专家 · '+('已启用' if a['enabled'] else '已停用'))
        cards=public_expert_cards(caps.get('experts',[]),caps.get('teams',[]))
        teams=[{**t,'kind':'team','category':TEAM_EXPERT_PROFILES.get(t['id'],('其他专家团',''))[0],
                'description':TEAM_EXPERT_PROFILES.get(t['id'],('','多岗位协作，按任务动态规划'))[1]} for t in caps.get('teams',[])]
        featured=[a for a in cards if a['kind']=='team']
        basic=[a for a in cards if a['kind']=='agent' and a.get('enabled',True)]
        self.cache_composer_catalog(agents,caps)
        self.expert_list.set_profiles([dict(a,category=expert_category(a)) for a in basic],names)
        self.team_list.set_profiles(teams,names)
        self.basic_list.set_profiles(basic,names)
        self.update_expert_chip()
        self.skill_list.set_items(caps.get('skills',[]))
        self.connector_list.set_items(caps.get('connectors',[]))
        self.project_tools.update_connector_card()
        self.filter_experts(self.expert_search.text()); self.skill_list.filter_text(self.skill_list_search.text()); self.connector_list.filter_text(self.connector_list_search.text())
        self.fill_list(self.schedule_list,result['schedules'],lambda a:f"{a['status']} · {datetime.fromtimestamp(a['due_at']):%m-%d %H:%M:%S} · {a['instruction'][:50]}")
        self.schedule_list.setVisible(bool(result['schedules'])); self.schedule_empty.setVisible(not result['schedules'])
        self.fill_list(self.note_list,result['notes'],lambda a:a['title']+' · '+a['preview'][:50])
        for combo,items,title in ((self.schedule_agent,[a for a in agents if a['enabled']],'自动团队编排'),(self.task_skill,caps.get('skills',[]),'不指定技能'),(self.task_team,caps.get('teams',[]),'自动团队编排'),(self.schedule_team,caps.get('teams',[]),'不指定专家团')):
            old=combo.currentData() if combo.currentIndex()>=0 else combo.property('staleSelection'); combo.clear(); combo.addItem(title,None)
            for a in items: combo.addItem(a['name'],a['id'])
            idx=combo.findData(old); combo.setCurrentIndex(idx); combo.setProperty('staleSelection',old if idx<0 else None)
            if idx<0:self.statusBar().showMessage('所选能力已不可用，请重新选择。')

    def show_employee(self,current,previous):
        if current is None: return
        a=current.data(Qt.ItemDataRole.UserRole); self.employee_name.setText(a['name']); self.employee_prompt.setPlainText(a['prompt']); self.employee_enabled.setChecked(bool(a['enabled']))

    def save_employee(self,new):
        a=self.item_data(self.employee_list)
        if not new and not a: return
        name=self.employee_name.text().strip(); prompt=self.employee_prompt.toPlainText().strip(); enabled=self.employee_enabled.isChecked()
        if not name or not prompt: QMessageBox.warning(self,'专家','填写名称及职责。'); return
        aid='agent_'+uuid.uuid4().hex[:12] if new else a['id']
        self.mutate_refresh(lambda api:api.put_agent(aid,name,prompt,enabled),'保存私人专家')

    def mutate_refresh(self,operation,label):
        query=self.note_query.text().strip()
        def work():
            api=self.client.api; operation(api)
            return {'agents':api.agents(),'caps':api.capabilities(),'schedules':api.schedules(),'notes':api.notes(query)}
        self.submit('features',work,label+'…')

    def run_employee(self):
        a=self.item_data(self.employee_list); task=self.employee_instruction.text().strip()
        if self.task_active or self.poll_inflight:
            self.statusBar().showMessage('已有监控任务，请先查看或取消。');return
        if not a or not a['enabled'] or not task or self.busy: return
        if QMessageBox.question(self,'确认','将任务交给该助理（正式环境消耗模型额度）？')!=QMessageBox.StandardButton.Yes: return
        self._pending_profile_name=a['name'];self._pending_task_title=task;self._pending_task_source='task'
        self.submit('task_submit',lambda:self.client.api.create_job(task,employee_id=a['id']),'提交专家任务…')

    def copy_basic_expert(self, profile):
        current=self._catalog_profiles.get(('agent',profile['id']))
        if not current or not current.get('prompt') or self.busy:return
        aid='agent_'+uuid.uuid4().hex[:12]
        self.mutate_refresh(lambda api:api.put_agent(aid,current['name'],current['prompt'],True),'复制私人专家')

    def change_connector_category(self,category):
        for name,button in self.connector_filters:button.setChecked(name==category)
        self.connector_list.filter_category(category)

    def connector_action(self, data, action):
        if not self.logged_in or self.busy:return
        current=self._composer_connectors.get(data.get('id'))
        if not current or current.get('status') not in ('available','approval_required'):return
        if current['id']=='feishu.cli':
            if action=='details':self.project_tools.open_details()
            elif action=='disconnect':self.project_tools.disconnect_feishu()
            elif action=='use':self.project_tools.connect_feishu(True)
            else:self.project_tools.connect_feishu(False)
        elif current['id']=='library.search':self.open_library()
        elif current['id']=='workspace.read_text':self.open_local_tools()
        elif current['id'] in ('github','gitlab','arxiv','semantic-scholar','openalex','crossref','huggingface'):self.open_studio600()

    def add_schedule(self):
        task=self.schedule_instruction.text().strip(); delay=self.schedule_delay.value(); aid=self.schedule_agent.currentData(); team=self.schedule_team.currentData()
        if not task:return
        if self.schedule_agent.currentIndex()<0 or self.schedule_team.currentIndex()<0:
            QMessageBox.warning(self,'定时任务','原选中能力不可用，请重新选择。');return
        if aid and team:
            QMessageBox.warning(self,'定时任务','请选择一个专家或专家团，不能同时指定。');return
        if QMessageBox.question(self,'确认','服务端到期将执行一次任务（正式环境消耗模型额度），继续？')!=QMessageBox.StandardButton.Yes:return
        self.mutate_refresh(lambda api:api.create_schedule(task,delay,aid,team_id=team),'创建定时任务')

    def cancel_schedule(self):
        a=self.item_data(self.schedule_list)
        if a and a['status']=='scheduled':self.mutate_refresh(lambda api:api.cancel_schedule(a['id']),'取消定时任务')

    def open_scheduled_task(self):
        a=self.item_data(self.schedule_list)
        if a and a.get('task_id'):
            self.clear_navigation(); self.work_pages.setCurrentIndex(0);self.task_tabs.setCurrentIndex(1);self.task_id_input.setText(a['task_id']);self.query_task()

    def add_note(self):
        title=self.note_title.text().strip();content=self.note_content.toPlainText()
        if title and content.strip(): self.mutate_refresh(lambda api:api.add_note(title,content),'保存资料')

    def view_note(self):
        a=self.item_data(self.note_list)
        if a:self.submit('note_view',lambda:self.client.api.note(a['id']),'读取个人资料…')

    def import_note(self):
        self.show_personal_library()
        path,_=QFileDialog.getOpenFileName(self,'选择 UTF-8 文本','','Text (*.txt *.md *.csv *.json)')
        if not path:return
        if QMessageBox.question(self,'授权','将选中的文件全文保存至当前账号的 Brain？不要选择密钥或敏感资料。')!=QMessageBox.StandardButton.Yes:return
        self.mutate_refresh(lambda api:api.add_note(Path(path).name,ApprovedRead(path).read()),'导入资料')

    def export_personal(self):
        if QMessageBox.question(self,'确认导出','导出包含私人对话与任务内容，请仅保存到可信目录，不作为默认训练授权。继续？')!=QMessageBox.StandardButton.Yes:return
        path,_=QFileDialog.getSaveFileName(self,'保存个人数据','tongyu-personal.jsonl','JSONL (*.jsonl)')
        if path:self.submit('export',lambda:self.client.api.export_data(path),'正在导出当前账号数据…')

    def reset_features(self):
        for widget in (self.employee_list,self.expert_list,self.team_list,self.basic_list,self.skill_list,self.connector_list,self.schedule_list,self.note_list):widget.clear()
        if self._composer_popup is not None:self._composer_popup.close()
        self._catalog_profiles={}; self._composer_skills={}; self._composer_connectors={}; self._composer_catalog_at=None; self._composer_pending_category=None
        self.change_connector_category('全部')
        self.clear_composer_options(); self.change_market_category('全部')
        for widget in (self.employee_name,self.employee_prompt,self.employee_instruction,self.schedule_instruction,self.note_query,self.note_title,self.note_content,self.task_library,self.assistant_input,self.expert_search,self.skill_list_search,self.connector_list_search):widget.clear()
        self.employee_enabled.setChecked(True);self.task_skill.clear();self.task_skill.addItem('不指定技能',None)
        self.schedule_agent.clear();self.schedule_agent.addItem('自动团队编排',None)
        self.task_team.clear();self.task_team.addItem('自动团队编排',None)
        self.schedule_team.clear();self.schedule_team.addItem('不指定专家团',None)
        self.schedule_editor.hide(); self.schedule_list.hide(); self.schedule_empty.show(); self.library_pages.setCurrentIndex(0); self.clear_navigation(); self.work_pages.setCurrentIndex(0)

    def set_busy(self, busy, status=''):
        self.busy = busy
        self.login_page.setEnabled(not busy)
        self.chat_page.setEnabled(not busy)
        for w in (self.sessions, self.refresh, self.new, self.send, self.input, self.disconnect_button, self.logout_button, self.task_submit, self.task_input, self.task_id_input, self.task_refresh, self.task_cancel, self.task_recent, self.local_read):
            w.setEnabled(not busy)
        self.send.setEnabled(not busy and self.logged_in)
        self.statusBar().showMessage(status)

    def submit(self, name, func, status):
        if self.busy:
            return
        self.set_busy(True, status)
        def job():
            try:
                result = func()
                self.bus.result.emit(name, result)
            except (BrainError, ConnectionErrorSafe) as exc:
                self.bus.failure.emit(name, str(exc))
            except Exception as exc:
                self.bus.failure.emit(name, '操作失败：' + type(exc).__name__ + '。请检查连接及配置。')
        self.pool.submit(job)

    def register_account(self):
        if self.busy or self.mode.currentIndex()==2:
            return
        if not self.username.text().strip() or len(self.password.text())<12:
            QMessageBox.warning(self,'注册','请先填写用户名及至少 12 字符的密码。'); return
        confirm,ok=QInputDialog.getText(self,'注册','确认密码',QLineEdit.EchoMode.Password)
        if not ok: return
        if confirm != self.password.text():
            QMessageBox.warning(self,'注册','两次密码不一致'); return
        self.connect_account(False,True)

    def connect_account(self, automatic=False, register=False):
        if self.busy:
            return
        try:
            mode = ('ssh', 'forwarded', 'demo','dev','https')[self.mode.currentIndex()]
            settings = ConnectionSettings(mode, self.host.text().strip(), int(self.port.text()) if mode == 'ssh' else 58222,
                                          self.ssh_user.text().strip(), self.known_hosts.text().strip(), self.brain_url)
            settings.validate()
        except (ValueError, ConnectionErrorSafe) as exc:
            self.statusBar().showMessage(str(exc)); return
        username = self.username.text().strip()
        password, ssh_password = self.password.text(), self.ssh_password.text()
        remember = self.remember.isChecked() and mode in ('ssh','https')
        if automatic and not remember:
            self.statusBar().showMessage('请勾选记住凭据并使用此前保存的账号和 SSH 设置。'); return
        if mode != 'demo' and (not username or (not automatic and not password)):
            self.statusBar().showMessage('请输入 Tongyu 账号和密码'); return
        self.password.clear(); self.ssh_password.clear()
        def connect():
            result=self.client.connect(settings,username,password,ssh_password,remember,automatic,register)
            try:result['tasks']=self.client.api.tasks()
            except BrainError:result['tasks']=None;result['history_warning']='协作任务历史暂不可用，请刷新。'
            return result
        self.submit('login',connect,'正在连接云端并验证账号…')

    def recent_selection(self):
        if self.work_pages.currentIndex()==0 and self.task_tabs.currentIndex()==1 and self.task_id:
            return ('task',self.task_id)
        if self.work_pages.currentIndex()==0 and self.task_tabs.currentIndex()==0 and self.session_id:
            return ('session',self.session_id)
        return None

    def repaint_recent(self):
        selection=self.recent_selection();scroll=self.sessions.verticalScrollBar().value()
        rows=self.recent_state.rows()
        # Avoid rebuilding unchanged rows on every timer tick.
        signature=(selection,[(r['kind'],r['id'],r.get('title'),r.get('status'),r.get('source')) for r in rows])
        if getattr(self,'_recent_signature',None)==signature:return
        self._recent_signature=signature
        self.sessions.blockSignals(True);self.sessions.clear()
        try:
            for row in rows:
                kind,rid=row['kind'],row['id'];status=row.get('status')
                prefix=('飞书 · ' if row.get('source')=='feishu' else '协作 · ') if kind=='task' else ''
                mark={'queued':'○','planning':'○','running':'●','failed':'!','cancelled':'–','interrupted':'–','succeeded':'✓'}.get(status,'') if kind=='task' else ''
                item=QListWidgetItem((mark+' ' if mark else '')+prefix+row['title'])
                item.setData(Qt.ItemDataRole.UserRole,dict(row));item.setToolTip(prefix+row['title']+(('\n状态：'+status) if status else '')+'\n右键管理记录')
                self.sessions.addItem(item)
                if selection==(kind,rid):self.sessions.setCurrentItem(item)
        finally:self.sessions.blockSignals(False)
        self.sessions.verticalScrollBar().setValue(scroll)

    def set_sessions(self,items,selected=None):
        self.recent_state.set_sessions(items);self.repaint_recent()

    def select_session(self,current,previous=None):
        if current is None or self.busy:return
        row=current.data(Qt.ItemDataRole.UserRole)
        if isinstance(row,dict):self.open_history(row['kind'],row['id'])

    def open_history(self,kind,rid):
        if self.busy or not self.logged_in:return
        if kind=='task':
            self.clear_navigation();self.work_pages.setCurrentIndex(0);self.task_tabs.setCurrentIndex(1)
            self.task_id_input.setText(rid);self.query_task();return
        if kind!='session':return
        self.return_chat();self.clear_composer_options();self.workspace.clear_selection()
        self.session_id=None;self.render_timer.stop();self._messages=[];self.output.clear();self.input.clear()
        self.submit('history',lambda:self.client.api.history(rid),'正在读取会话…')

    def selected_history_menu(self):
        item=self.sessions.currentItem()
        if item:self.history_menu(item.data(Qt.ItemDataRole.UserRole),self.history_delete.mapToGlobal(QPoint(0,self.history_delete.height())))
        else:self.statusBar().showMessage('请先选择一条会话或协作任务。')

    def recent_menu(self,pos):
        item=self.sessions.itemAt(pos)
        if item:self.history_menu(item.data(Qt.ItemDataRole.UserRole),self.sessions.viewport().mapToGlobal(pos))

    def history_menu(self,row,pos):
        if self.busy or not self.logged_in or not isinstance(row,dict):return
        menu=QMenu(self);open_action=menu.addAction('打开');delete_action=menu.addAction('删除会话' if row['kind']=='session' else '删除任务记录')
        choice=menu.exec(pos)
        if choice==open_action:self.open_history(row['kind'],row['id'])
        elif choice==delete_action:self.delete_history(row['kind'],row['id'])

    def delete_selected_history(self):
        item=self.sessions.currentItem()
        if item:
            row=item.data(Qt.ItemDataRole.UserRole);self.delete_history(row['kind'],row['id'])

    def delete_history(self,kind,rid):
        if self.busy or not self.logged_in:return
        row=self.recent_state.get(kind,rid) or {}
        if kind=='task' and (rid==self._monitor_id or row.get('status') in ACTIVE or (self.project_tools.run and self.project_tools.run.tid==rid)):
            QMessageBox.information(self,'删除任务','请先完成或取消该任务，再删除记录。');return
        label='会话' if kind=='session' else '协作任务'
        if QMessageBox.question(self,'确认删除','永久删除当前账号的'+label+'及其云端历史？此操作不可撤销。不会撤回已经执行的飞书操作，也不会删除本地项目文件；对应未应用的暂存修改将丢弃。',QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.No,QMessageBox.StandardButton.No)!=QMessageBox.StandardButton.Yes:return
        api=self.client.api
        self.submit('history_delete',lambda:(kind,rid,api.delete_history(kind,rid)),'正在删除记录…')

    def refresh_history(self):
        sid=self.session_id if self.recent_selection() and self.recent_selection()[0]=='session' else None
        api=self.client.api
        def load():
            sessions=api.sessions();tasks=api.tasks()
            missing=False;history=None
            if sid:
                try:history=api.history(sid)
                except BrainError as exc:
                    if 'HTTP 404' not in str(exc):raise
                    missing=True
            return sessions,history,tasks,missing
        self.submit('refresh',load,'正在同步会话与协作任务…')

    def new_session(self):
        title=' '.join((self._pending_message or '新会话').split())[:40]
        def create():
            sid = self.client.api.create_session(title)
            return self.client.api.sessions(), self.client.api.history(sid)
        self.submit('refresh', create, '正在创建会话…')

    def start_draft(self):
        # Do not create an empty server session merely by opening the home page.
        self.clear_composer_options()
        if getattr(self,'workspace',None):self.workspace.clear_selection()
        self.session_id=None; self.render_timer.stop(); self._messages=[]; self._pending_message=None; self.continue605.hide()
        self.sessions.blockSignals(True); self.sessions.setCurrentRow(-1); self.sessions.blockSignals(False)
        self.output.clear(); self.input.clear(); self.heading.setText('新任务'); self.set_home(True); self.detail.setText('内容由 AI 生成，请核实重要信息'); self.send.setEnabled(self.logged_in and not self.busy);self.repaint_recent()

    def render_history(self, history):
        self.session_id=history['session_id']; self.heading.setText(history.get('title','会话'))
        self.render_timer.stop(); self._messages=[dict(role=m['role'],content=m['content'],finish_reason=m.get('finish_reason')) for m in history['messages']];self.update_continue605()
        self.set_home(not self._messages); self.output.clear(); self.render_conversation()
        self.output.verticalScrollBar().setValue(self.output.verticalScrollBar().maximum())
        label='离线内存' if getattr(self.client.api,'is_demo',False) else '云端已保存'
        self.detail.setText(f"{label} {history['turns']} 轮对话"+(' · 仅展示最近记录' if history.get('truncated') else ''));self.repaint_recent()

    @Slot(str)
    def show_web_progress(self,text):
        if self.busy:self.statusBar().showMessage(text);self.detail.setText(text)

    def append_delta(self,text):
        if not self._messages or self._messages[-1]['role']!='assistant':return
        self._messages[-1]['content']+=text
        if not self.render_timer.isActive():self.render_timer.start()

    def send_message(self):
        text=self.input.toPlainText().strip(); sid=self.session_id
        if not self.logged_in or not text or self.busy:return
        if (getattr(self,'_chosen_expert',None) or getattr(self,'_composer_mode','chat')=='auto'
                or getattr(self,'_composer_skill',None) or getattr(self,'_composer_query',None)):
            self.submit_chosen_expert(text); return
        if getattr(self,'project_tools',None) and self.project_tools.start(text,{},'Tongyu · 智能执行'):return
        if not sid:
            # Create the session once, then send once after a successful response.
            self._pending_message=text; self.new_session(); return
        workspace=getattr(self,'workspace',None)
        prepared=workspace.prepare(text) if workspace else (text,None)
        if prepared is None:return
        wire,context=prepared
        if workspace:workspace.begin_stream(context,sid)
        self.set_home(False); self.input.clear(); self._messages.extend([{'role':'user','content':wire},{'role':'assistant','content':''}]); self.render_conversation(); self.detail.setText('生成中…')
        self.continue605.hide();effort=self._effort605
        self.submit('stream',lambda:self.client.api.stream(sid,wire,self.bus.delta.emit,self.bus.web_progress.emit,effort=effort),'正在接收云端回答…')

    def submit_task(self):
        text = self.task_input.toPlainText().strip()
        if not text or self.busy:
            return
        if self.task_active or self.poll_inflight:
            QMessageBox.information(self, 'Tongyu', '请先等待或取消当前监控任务。'); return
        demo = getattr(self.client.api, 'is_demo', False)
        if self.task_team.currentIndex()<0 or self.task_skill.currentIndex()<0:
            QMessageBox.warning(self,'确认任务','所选专家团或技能不可用，请重新选择。');return
        target=self.task_team.currentText()
        prompt = '提交离线模拟任务？' if demo else '执行模式：'+target+'\n将调用云端模型；正式环境消耗 Qwen API 额度。继续？'
        if QMessageBox.question(self, '确认任务', prompt) != QMessageBox.StandardButton.Yes:
            return
        skill=self.task_skill.currentData(); query=self.task_library.text().strip() or None; team=self.task_team.currentData()
        if getattr(self,'project_tools',None) and self.project_tools.start(text,{'skill_id':skill,'library_query':query,'team_id':team},target):return
        workspace=getattr(self,'workspace',None)
        prepared=workspace.prepare(text) if workspace else (text,None)
        if prepared is None:return
        wire,context=prepared
        if workspace:workspace.begin_job(context)
        self._pending_profile_name=target;self._pending_task_title=text;self._pending_task_source='task'
        self.task_subject.setText(target+' · '+text[:90])
        self.submit('task_submit', lambda: self.client.api.create_job(wire,skill_id=skill,library_query=query,team_id=team) if (skill or query or team or context) else Workflow(self.client.api).submit(wire), '提交任务中…')

    def query_task(self):
        tid=self.task_id_input.text().strip()
        if not tid or self.busy:return
        # Reopen the same live task without discarding its lease, worker or timer.
        if tid==self._monitor_id:
            self.task_id=tid;self._steps_snapshot=None;self._last_task_text=None
            if self._monitor_snapshot:self.render_task(self._monitor_snapshot)
            else:
                self.task_subject.setText((self.recent_state.get('task',tid) or {}).get('title','协作任务'));self.task_summary.setText('正在获取最新状态');self.task_output.render('等待云端状态…');self.step_list.clear();self.step_detail.clear();self.project_tools.review_button.hide();self.project_tools.label.hide();self.workspace.task_button.hide()
            self.repaint_recent();self.task_timer.start();self.poll_task();return
        self.task_id=tid;self._view_snapshot=None;self._last_task_text=None;self.task_subject.setText('正在读取任务');self._steps_snapshot=None;self.advanced_panel.hide()
        self.step_list.clear();self.step_detail.clear();self.task_output.render('正在读取云端任务…');self.task_summary.setText('正在读取任务');self.project_tools.label.hide();self.project_tools.review_button.hide();self.workspace.task_button.hide();self.repaint_recent()
        self.submit('task_status',lambda:Workflow(self.client.api).inspect(tid),'查询任务中…')

    def poll_task(self):
        # A dedicated serial polling worker services tool requests even while the
        # foreground worker loads a different conversation or streams a chat.
        if not (self.logged_in and self.task_active and not self._leaving and not self.poll_inflight and self._monitor_id):return
        tid=self._monitor_id;generation=self._task_generation;api=self.client.api;self.poll_inflight=True
        run=self.project_tools.run
        def job():
            try:
                result=run.tick() if run and run.tid==tid else Workflow(api).inspect(tid)
                if result.get('task_id')!=tid or result.get('status') not in ACTIVE|TERMINAL:raise BrainError('任务状态或身份不一致。')
                error=None
            except (BrainError,ConnectionErrorSafe) as exc:result=None;error=str(exc)
            except Exception as exc:result=None;error='查询失败：'+type(exc).__name__
            self.bus.result.emit('task_poll',(generation,tid,result,error))
        self.poll_pool.submit(job)

    def cancel_task(self):
        tid=self.task_id_input.text().strip()
        if not tid or self.busy:return
        if QMessageBox.question(self,'确认取消','取消此云端任务？已经执行的飞书操作无法撤回。')!=QMessageBox.StandardButton.Yes:return
        if tid==self._monitor_id:self.project_tools.close_gate()
        self.submit('task_cancel',lambda:Workflow(self.client.api).cancel(tid),'正在取消任务…')

    def recent_tasks(self):
        self.submit('task_recent',lambda:Workflow(self.client.api).recent(),'获取任务列表…')

    def render_task(self, task, update_id=True):
        self.task_id=task['task_id']
        if update_id and self.task_id_input.text()!=self.task_id:self.task_id_input.setText(self.task_id)
        translated={'queued':'排队中','planning':'规划中','running':'执行中','succeeded':'已完成','failed':'失败','cancelled':'已取消','cancelling':'取消中','interrupted':'已中断'}
        status=task['status']; lines=['## 任务执行进度','任务 ID：`'+self.task_id+'`','状态：**'+translated.get(status,status)+'**（'+status+'）','']
        steps=task.get('steps',[])
        if getattr(self,'step_list',None) is not None:self.update_step_list(task)
        if steps:
            lines.extend(['| 执行步骤 | 专家 | 状态 |','| --- | --- | --- |'])
            for step in steps:
                safe=lambda value:str(value).replace('|','\\|').replace('\n',' ')
                state=step['status']; lines.append('| '+safe(step['id'])+' | '+safe(self._agent_names.get(step['agent_id'],step['agent_id']))+' | '+safe(translated.get(state,state))+' |')
            for step in steps:
                if step.get('error'):lines.extend(['', '步骤异常：'+str(step['error'])])
        if task.get('error'):lines.extend(['','任务错误：'+str(task['error'])])
        if task.get('result'):lines.extend(['','---','','## 最终结果','',str(task['result'])])
        display='\n'.join(lines)
        if display!=self._last_task_text:
            self._last_task_text=display; self.task_output.render(display)
        self._view_snapshot=task
        self.workspace.task_update(task,visible=True);self.project_tools.task_update(task,visible=True)
        self.repaint_recent()

    def remember_task(self,task):
        tid=task['task_id'];self.recent_state.upsert_task(task)
        if tid==self._monitor_id:
            self._monitor_snapshot=task
            if task['status'] not in ACTIVE:
                self.task_active=False;self._monitor_id=None;self.task_timer.stop()
            self.workspace.task_update(task,visible=False);self.project_tools.task_update(task,visible=False)
        self.repaint_recent()

    def inspect_task_result(self,task):
        tid=task['task_id'];status=task['status']
        if status in ACTIVE and not self._monitor_id and not self.poll_inflight:
            self._monitor_id=tid;self._task_generation+=1;self.task_active=True;self.task_timer.start()
        elif not self._monitor_id and not self.poll_inflight and status not in ACTIVE:self.task_active=False
        self.remember_task(task);self.render_task(task)


    def update_step_list(self, task):
        steps=task.get('steps',[]); status=task['status']
        total=len(steps); done=sum(s.get('status')=='succeeded' for s in steps)
        subject=task.get('instruction')
        if subject:
            profile_name=self._task_profile_names.get(task['task_id'])
            self.task_subject.setText((profile_name+' · ' if profile_name else '')+' '.join(display_instruction(subject).split())[:120])
        summary={'planning':'正在规划','queued':'等待执行','running':'协作中','succeeded':'已完成','failed':'任务失败','cancelled':'已取消','interrupted':'已中断','cancelling':'取消中'}.get(status,status)
        self.task_summary.setText(f'{summary}  ·  {done}/{total} 步完成' if total else summary)
        signature=(task['task_id'],steps)
        if self._steps_snapshot==signature:return
        self._steps_snapshot=signature
        previous=self.step_list.currentItem(); old=previous.data(Qt.ItemDataRole.UserRole)['id'] if previous else None
        self.step_list.blockSignals(True); self.step_list.clear(); target=None
        icons={'succeeded':'✓','running':'●','failed':'!','queued':'○','cancelled':'–'}
        for step in steps:
            name=self._agent_names.get(step['agent_id'],step['agent_id']); state=step['status']
            item=QListWidgetItem(f"{icons.get(state,'○')}  {name}  ·  {state}")
            item.setData(Qt.ItemDataRole.UserRole,step); self.step_list.addItem(item)
            if step['id']==old:target=item
        if target is None and self.step_list.count():target=self.step_list.item(0)
        if target:self.step_list.setCurrentItem(target)
        self.step_list.blockSignals(False); self.show_step_detail(target,None)

    def show_step_detail(self,current,previous):
        if current is None:self.step_detail.clear();return
        step=current.data(Qt.ItemDataRole.UserRole)
        name=self._agent_names.get(step['agent_id'],step['agent_id'])
        deps=', '.join(str(x) for x in step.get('depends_on',[])) or '无上游依赖'
        lines=['## '+name,'状态：'+str(step['status']),'依赖：'+deps,'','### 任务指令',str(step.get('instruction') or '尚无指令')]
        if step.get('result'):lines+=['','### 实际输出',str(step['result'])]
        if step.get('error'):lines+=['','### 异常',str(step['error'])]
        self.step_detail.render('\n\n'.join(lines))


    def read_local(self):
        path, _ = QFileDialog.getOpenFileName(self, '选择用于联调的文本文件', '', 'Text (*.txt *.md *.csv *.json *.log *.py *.yaml *.yml *.xml *.ini *.toml)')
        if not path:
            return
        demo = getattr(self.client.api, 'is_demo', False)
        prompt = ('离线演示，只读取本地文件：' if demo else '确认将以下文件的文本内容返回给你当前账号的云端 Brain？请勿选择密钥或敏感文件：')
        if QMessageBox.question(self, '授权读取', prompt + '\n' + path) != QMessageBox.StandardButton.Yes:
            return
        self.local_output.setPlainText('正在执行单次读取联调…')
        self.submit('local_read', lambda: run_device_check(self.client.api, path), '本地工具联调中…')

    def clear_chat(self):
        self.task_timer.stop(); self._leaving=False;self.task_active=False; self.task_id=None; self._monitor_id=None;self._monitor_snapshot=None;self._view_snapshot=None;self.recent_state.clear();self._recent_signature=None;self._pending_task_title=None;self._pending_task_source=None;self._task_generation+=1; self._last_task_text=None
        self.render_timer.stop(); self._messages=[]; self._pending_message=None; self._agent_names={}
        self._levels605=[];self._effort605=None;self.update_thinking605();self.continue605.hide()
        self.task_id_input.clear(); self.task_input.clear(); self.task_output.clear(); self.local_output.clear()
        self._steps_snapshot=None; self._task_profile_names={}; self._pending_profile_name=None; self.step_list.clear(); self.step_detail.clear(); self.task_subject.setText('等待任务提交'); self.task_summary.setText('尚未选择任务')
        self.logged_in = False; self.session_id = None
        if getattr(self,'project_tools',None):self.project_tools.reset()
        if getattr(self,'workspace',None):self.workspace.reset()
        self.reset_features()
        self.sessions.blockSignals(True); self.sessions.clear(); self.sessions.blockSignals(False)
        self.output.clear(); self.set_home(True); self.input.clear(); self.identity.clear(); self.model_label.setText("模型 ▾"); self.heading.setText('请选择或新建会话'); self.detail.setText('云端会话历史')
        self.pages.setCurrentWidget(self.login_page)

    def disconnect(self):
        if not self.project_tools.can_leave() or self.poll_inflight:return
        self._leaving=True;self.task_timer.stop();self.project_tools.close_gate()
        self.submit('disconnect', self.client.disconnect, '正在断开…')

    def logout(self):
        if not self.project_tools.can_leave() or self.poll_inflight:return
        self._leaving=True;self.task_timer.stop();self.project_tools.close_gate()
        self.submit('logout', self.client.logout, '正在退出…')

    @Slot(str, object)
    def on_result(self, name, result):
        if name=='task_poll':
            self.poll_inflight=False
            generation,tid,task,error=result
            if not self.logged_in or generation!=self._task_generation or tid!=self._monitor_id:return
            if error:
                self.task_timer.stop(); self.statusBar().showMessage(error+'；点击最近中的运行任务恢复监控，不会重复提交。');return
            self.remember_task(task)
            if self.task_id==tid:self.render_task(task,update_id=False)
            return
        self.set_busy(False, '就绪')
        if name in ('rc2_models','rc2_models_manage'):
            self.show_model_menu600(result,name=='rc2_models_manage');return
        if name=='rc2_model_selected':self.display_model600(result);return
        if name=='rc2_model_probe':QMessageBox.information(self,'模型测试',str(result.get('model',''))+'：'+('通过' if result.get('ok') else '未通过'));return
        if name=='rc2_admin_read':self.open_model_config600(result);return
        if name=='rc2_admin_saved':QMessageBox.information(self,'模型管理','个人模型配置已保存并生效，无需重启 Brain。');self.refresh_model600();return
        if name == 'feishu_check':
            self.project_tools.connected(result);return
        if name == 'composer_catalog':
            category=self._composer_pending_category; self._composer_pending_category=None
            if self.logged_in:
                self.cache_composer_catalog(*result); self.show_composer_popup(category)
            return
        if name == 'features':
            self.render_features(result); return
        if name == 'note_view':
            self.note_title.setText(result['title']); self.note_content.setPlainText(result['content']); return
        if name == 'export':
            QMessageBox.information(self,'数据导出',f'已保存 {result} 条 JSONL 记录。请妥善保管个人数据。'); return
        if name == 'login':
            self.logged_in = True
            self.work_pages.setCurrentIndex(0); self.task_tabs.setCurrentIndex(0)
            self.identity.setText(result['identity']['username'] + '  ·  ' + result['health']['model']); self.model_label.setText('模型 ▾')
            self.pages.setCurrentWidget(self.chat_page);self.recent_state.clear();self.recent_state.set_tasks(result.get('tasks') or []);self.set_sessions(result['items']); self.start_draft()
            if getattr(self,'workspace',None):self.workspace.login(result['identity'])
            QTimer.singleShot(0,self.refresh_model600)
            self.statusBar().showMessage(result.get('history_warning') or result['warning'] or ('已连接 · 旧版 Brain 仅支持原有对话与任务，扩展功能需 V0.5.0' if result['health']['version']=='0.3.0' else '已连接'))
        elif name == 'history':
            self.render_history(result); self.send.setEnabled(True)
            if getattr(self,'workspace',None):self.workspace.restore_history(result['session_id'])
        elif name == 'refresh':
            items,history=result[:2]
            if len(result)>2:
                tasks=result[2];active=self.recent_state.get('task',self._monitor_id)
                self.recent_state.set_tasks(tasks)
                if active and self._monitor_id not in self.recent_state.tasks:self.recent_state.upsert_task(active)
            self.set_sessions(items, history['session_id'] if history else None)
            if len(result)>3 and result[3]:self.start_draft();self.statusBar().showMessage('该会话已不存在。')
            if history:
                self.render_history(history); self.send.setEnabled(True)
                if self._pending_message is not None:
                    text=self._pending_message; self._pending_message=None; self.input.setPlainText(text); self.send_message()
        elif name == 'stream':
            if getattr(self,'workspace',None):self.workspace.end_stream(result)
            self.render_timer.stop()
            if self._messages and self._messages[-1]['role']=='assistant':
                self._messages[-1]['content']=result.get('answer',self._messages[-1]['content'])
                self._messages[-1]['finish_reason']=result.get('finish_reason') if result.get('history_saved') else None
            self.render_conversation();self.update_continue605()
            if result.get('history_saved') and self.session_id in self.recent_state.sessions:
                self.recent_state.sessions[self.session_id]['updated_at']=stamp();self.repaint_recent()
            if result['complete'] and getattr(self.client.api, 'is_demo', False):
                self.detail.setText('离线演示 · 仅内存保存')
            elif result['complete']:
                self.detail.setText(f"已保存 · {result['usage'].get('total_tokens', '?')} Token · {result.get('latency_ms', 0)/1000:.2f}s")
            elif result.get('history_saved'):
                label={'length':'达到模型原生输出上限','interrupted':'生成连接中断','cancelled':'生成已中止'}.get(result.get('finish_reason'),'回答未完整结束')
                self.detail.setText(label+' · 部分内容已保存')
            elif result.get('finish_reason')=='length':
                self.detail.setText('达到模型原生输出上限，未产生可保存的正文。')
            else:
                self.detail.setText('本轮未完整保存，请刷新历史确认。')
        elif name == 'task_submit':
            self.clear_navigation(); self.work_pages.setCurrentIndex(0); self.task_tabs.setCurrentIndex(1)
            self._task_generation+=1; self._last_task_text=None
            self.task_id=result;self._monitor_id=result;self._monitor_snapshot=None;self._view_snapshot=None;self.task_id_input.setText(result);self.task_active=True
            self.recent_state.upsert_task({'id':result,'status':'queued'},source=self._pending_task_source,title=self._pending_task_title)
            self._pending_task_title=None;self._pending_task_source=None;self.repaint_recent()
            if getattr(self,'workspace',None):self.workspace.job_created(result)
            if self._pending_profile_name:self._task_profile_names[result]=self._pending_profile_name
            self._pending_profile_name=None
            self._steps_snapshot=None;self.step_list.clear();self.step_detail.clear();self.task_summary.setText('已提交 · 等待规划');self.project_tools.review_button.hide();self.project_tools.label.hide();self.workspace.task_button.hide()
            self.advanced_panel.hide()
            self.task_output.render('## 已提交任务\n任务 ID：`'+result+'`\n\n等待云端状态（不会自动重复提交）')
            self.task_timer.start();self.poll_task()
        elif name == 'task_status':
            self.inspect_task_result(result)
        elif name == 'task_cancel':
            tid=result['task_id'];self.recent_state.upsert_task(result);self.repaint_recent()
            if tid==self._monitor_id:
                # Do not dispose the local run while a tool worker is in flight.
                self.task_timer.start();self.poll_task()
            elif self.task_id==tid:self.task_id_input.setText(tid);self.query_task()
            self.statusBar().showMessage('取消请求返回：'+result['status']+'；正在核验最终状态。')
        elif name=='history_delete':
            kind,rid,_=result;selected=self.recent_selection();self.recent_state.remove(kind,rid)
            if kind=='task':
                self.project_tools.completed.pop(rid,None);self.project_tools.progress.pop(rid,None);self.workspace.jobs.pop(rid,None);self.workspace.results.pop(rid,None);self._task_profile_names.pop(rid,None)
            warning=''
            if self.workspace.store:
                try:self.workspace.store.unbind(kind,rid);self.workspace.refresh_tree()
                except (BrainError,OSError):warning='；云端已删除，本地分组关联清理失败。'
            if kind=='session' and self.session_id==rid:self.start_draft()
            if kind=='task' and self.task_id==rid:
                self.task_id=None;self._view_snapshot=None;self._last_task_text=None;self._steps_snapshot=None;self.task_id_input.clear();self.task_subject.setText('等待任务提交');self.task_summary.setText('尚未选择任务');self.task_output.clear();self.step_list.clear();self.step_detail.clear();self.project_tools.label.hide();self.project_tools.review_button.hide();self.workspace.task_button.hide()
                if selected==('task',rid):self.return_chat()
            self.repaint_recent();self.statusBar().showMessage('已删除记录'+warning)
        elif name == 'task_recent':
            labels=[f"{t['id']} · {t['status']} · {t.get('title','协作任务')}" for t in result]
            if not labels:QMessageBox.information(self,'最近任务','暂无任务。')
            else:
                choice,ok=QInputDialog.getItem(self,'最近任务','选择已有任务查看状态（不会重复提交）',labels,0,False)
                if ok:self.task_id_input.setText(choice.split(' · ',1)[0]); self.query_task()
        elif name == 'local_read':
            title = '离线本地读取成功（未上传）' if result['mode'] == 'demo' else '真实 HTTP / WebSocket / 本地文件往返成功'
            self.local_output.setPlainText(title + '\n' + (result.get('warning') or '') + '\n\n' + result['output'])
        elif name in ('disconnect', 'logout'):
            self.clear_chat()
            if name == 'logout':
                self.remember.setChecked(False)
            self.statusBar().showMessage(result or '已断开')

    @Slot(str, str)
    def on_failure(self, name, message):
        self.set_busy(False, message)
        if name in ('logout','disconnect'):
            self._leaving=False
            if self.logged_in and self.client.api and self._monitor_id:self.task_timer.start()
        if getattr(self,'workspace',None):self.workspace.failed(name)
        if getattr(self,'project_tools',None):self.project_tools.failed(name)
        if name=='feishu_check' and self.project_tools.auth_failed():
            self.statusBar().showMessage('已取消飞书连接。');return
        if name == 'stream':
            self.render_timer.stop()
            if self._messages and self._messages[-1]['role']=='assistant':self._messages[-1]['content']+='\n\n[生成中断或状态未确认，请刷新历史；不会自动重发。]'
            self.render_conversation()
            self.detail.setText('本轮状态未确认')
        if name == 'history':
            self.session_id = None; self.send.setEnabled(False)
        if name=='refresh':self._pending_message=None
        if name=='composer_catalog':self._composer_pending_category=None
        if name.startswith('task_'):
            self._last_task_text=None
            if name=='task_submit':
                self.task_active=True;self._pending_profile_name=None;self._pending_task_title=None;self._pending_task_source=None
            if name in ('task_submit','task_status'):self.task_summary.setText('状态未确认');self.task_output.render('状态未确认：'+message+'。请查询最近任务，不要重复提交。')
        if name == 'local_read':
            self.local_output.setPlainText(message)
        if name == 'login':
            self.clear_chat()
        QMessageBox.warning(self, 'Tongyu', message)

    def closeEvent(self, event):
        if not self.project_tools.can_leave():event.ignore();return
        if self.busy or self.poll_inflight:
            self.statusBar().showMessage('当前请求尚未结束。请在返回结果后关闭。')
            event.ignore(); return
        if self._composer_popup is not None:self._composer_popup.close()
        if self.workspace.popup is not None:self.workspace.popup.close()
        self._leaving=True;self.task_timer.stop();self.project_tools.close_gate()
        self.client.disconnect()
        self.pool.shutdown(wait=False, cancel_futures=True);self.poll_pool.shutdown(wait=False,cancel_futures=True)
        event.accept()


def main():
    app = QApplication(sys.argv)
    app.setApplicationName('Tongyu Desktop')
    app.setStyle('Fusion')
    app.setStyleSheet(STYLE)
    window = Window(); window.show()
    QTimer.singleShot(0,window.recover_window)
    return app.exec()
