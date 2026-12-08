"""Owner 1: native Windows Qt workbench. Network I/O is serialized off the UI thread."""
import sys
import os
import uuid
import re
from pathlib import Path
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor
from PySide6.QtCore import QObject, Signal, Slot, Qt, QTimer, QSize
from PySide6.QtGui import QTextDocument
from PySide6.QtWidgets import (QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QFormLayout, QLabel, QLineEdit, QComboBox, QCheckBox, QPushButton, QStackedWidget,
    QListWidget, QListWidgetItem, QPlainTextEdit, QMessageBox, QFileDialog, QTabWidget,
    QInputDialog, QSpinBox, QTextBrowser, QMenu, QFrame, QSizePolicy,
    QListView, QGridLayout)
from .connection import ConnectionSettings, ConnectionErrorSafe
from .api import BrainError
from .settings import load_preferences
from .client import DesktopClient
from .workflow import Workflow, ACTIVE
from .executor import run_device_check, ApprovedRead


class Bus(QObject):
    result = Signal(str, object)
    failure = Signal(str, str)
    delta = Signal(str)


STYLE = """
QWidget { color:#203e50; font-family:'Microsoft YaHei UI','Segoe UI',sans-serif; font-size:13px; }
QMainWindow, QWidget#workspace, QWidget#homePanel { background:#fbfdfe; }
QWidget#sidebar { background:#e1f1fb; }
QWidget#sidebar QLabel, QWidget#sidebar QListWidget, QWidget#sidebar QPushButton { background:transparent; }
QLabel#brand { font-size:23px; font-weight:700; color:#14394d; }
QLabel#sectionTitle { font-size:22px; font-weight:600; color:#173c50; }
QLabel#homeTitle { font-size:29px; font-weight:700; color:#102f40; }
QLabel#muted { color:#748995; }
QLabel#cardTitle { font-size:14px; font-weight:600; color:#183b50; }
QLabel#cardDetail { color:#708592; font-size:12px; }
QListWidget#navigation, QListWidget#recent, QListWidget#cardList { border:0; background:transparent; padding:0; outline:0; }
QListWidget#navigation::item { padding:7px 10px; border-radius:6px; }
QListWidget#navigation::item:selected { background:#b8e2f8; color:#173c50; }
QListWidget#navigation::item:hover, QListWidget#recent::item:hover { background:#cfe8f5; }
QListWidget#recent::item { padding:6px 9px; border-radius:5px; }
QListWidget#recent::item:selected { background:#c5e5f7; }
QWidget#sidebar QPushButton#newTask { text-align:left; border:0; font-weight:600; }
QWidget#sidebar QPushButton#newTask[active="true"] { background:#b8e2f8; }
QWidget#sidebar QPushButton#profile { text-align:left; border:0; }
QPushButton#navAction { text-align:left; border:0; padding:7px 11px; }
QPushButton#navAction:hover { background:#cde8f7; }
QFrame#composer { background:#fff; border:1px solid #c9e0ec; border-radius:17px; }
QFrame#composer QPlainTextEdit { border:0; background:transparent; padding:8px; }
QFrame#card { background:#fff; border:1px solid #dce8ee; border-radius:10px; }
QFrame#card[selected='true'] { border:2px solid #4ba3d1; background:#eef8fc; }
QFrame#banner { background:#e9f3f9; border:1px solid #dfebf1; border-radius:10px; }
QPushButton#quickTask { background:#f2f8fb; border:1px solid #e1ecf1; border-radius:15px; padding:8px 12px; text-align:left; }
QPushButton#teamBanner { background:#e5eff8; border:1px solid #d3e5ef; border-radius:12px; text-align:left; padding:14px; font-weight:600; }
QPushButton#teamBanner:hover { background:#d5eaf8; }
QPushButton#chip { background:#fff; border:1px solid #e0ecf2; border-radius:15px; padding:6px 10px; }
QTabWidget::pane { border:0; background:transparent; }
QTabBar::tab { padding:9px 15px; color:#6a808c; background:transparent; }
QTabBar::tab:selected { color:#14394d; font-weight:600; border-bottom:2px solid #2690c2; }
QLineEdit,QPlainTextEdit,QTextBrowser,QListWidget,QComboBox,QSpinBox { background:#fff; border:1px solid #d5e5ec; border-radius:7px; padding:7px; selection-background-color:#d7ebf7; selection-color:#14394d; }
QTextBrowser#conversation { border:0; background:transparent; padding:14px; }
QListWidget::item { padding:7px; border-radius:6px; }
QListWidget::item:selected { background:#e0f0fa; color:#173c50; }
QListWidget#cardList::item { padding:0; border:0; background:transparent; }
QListWidget#cardList::item:selected { background:transparent; }
QPushButton { background:#fff; border:1px solid #d5e5ec; border-radius:7px; padding:8px 13px; }
QPushButton:hover { background:#e9f5fa; }
QPushButton#primary { background:#1783bd; color:#fff; border:0; font-weight:600; }
QPushButton#primary:hover { background:#116b9f; }
QPushButton:disabled { color:#93a5af; background:#edf2f5; }
QScrollBar:vertical { background:transparent; width:9px; margin:0; }
QScrollBar::handle:vertical { background:#c5d9e4; border-radius:4px; min-height:24px; }
QScrollBar::add-line:vertical,QScrollBar::sub-line:vertical { height:0; }
QMenu { background:white; border:1px solid #d5e5ec; padding:5px; }
QMenu::item { padding:8px 22px 8px 12px; border-radius:5px; }
QMenu::item:selected { background:#e1f1fa; }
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


class Window(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle('Tongyu Desktop')
        self.resize(1320, 850)
        self.setMinimumSize(900, 640)
        self.client = DesktopClient()
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix='tongyu-net')
        self.bus = Bus()
        self.bus.result.connect(self.on_result)
        self.bus.failure.connect(self.on_failure)
        self.bus.delta.connect(self.append_delta)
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
        self.render_timer = QTimer(self); self.render_timer.setSingleShot(True)
        self.render_timer.setInterval(100); self.render_timer.timeout.connect(self.render_conversation)
        self.task_timer = QTimer(self)
        self.task_timer.setInterval(2000)
        self.task_timer.timeout.connect(self.poll_task)
        self.pages = QStackedWidget()
        self.setCentralWidget(self.pages)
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

    def build_login(self):
        self.login_page = QWidget()
        layout = QVBoxLayout(self.login_page)
        layout.addStretch(1)
        panel = QWidget(); panel.setMaximumWidth(590)
        form_layout = QVBoxLayout(panel)
        title = QLabel('Tongyu'); title.setObjectName('brand'); form_layout.addWidget(title)
        sub = QLabel('个人智能体 · 安全连接云端大脑'); sub.setObjectName('muted'); form_layout.addWidget(sub)
        form = QFormLayout(); self.form=form; form.setVerticalSpacing(9)
        self.mode = QComboBox(); self.mode.addItems(['自动 SSH 隧道', '已有本地端口转发（首次真实联调）', '离线演示（无服务器）', '本地开发联调（模拟模型，18761）','HTTPS 云端服务'])
        form.addRow('连接方式', self.mode)
        self.host = QLineEdit(); form.addRow('SSH 主机', self.host)
        self.port = QLineEdit(); form.addRow('SSH 端口', self.port)
        self.ssh_user = QLineEdit(); form.addRow('SSH 用户名', self.ssh_user)
        self.ssh_password = QLineEdit(); self.ssh_password.setEchoMode(QLineEdit.EchoMode.Password); form.addRow('SSH 密码', self.ssh_password)
        self.known_hosts = QLineEdit(); form.addRow('已验证主机密钥', self.known_hosts)
        self.username = QLineEdit(); self.username.setPlaceholderText('例如 owner'); form.addRow('Tongyu 账号', self.username)
        self.password = QLineEdit(); self.password.setEchoMode(QLineEdit.EchoMode.Password); form.addRow('Tongyu 密码', self.password)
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
        sidebar=QWidget(); sidebar.setObjectName('sidebar'); sidebar.setFixedWidth(230)
        side=QVBoxLayout(sidebar); side.setContentsMargins(10,14,10,10); side.setSpacing(6)
        brand=QLabel('Tongyu'); brand.setObjectName('brand'); side.addWidget(brand)
        version=QLabel('个人工作台 · UI 0.5.1'); version.setObjectName('muted'); side.addWidget(version)
        self.new=QPushButton('＋  新建任务'); self.new.setObjectName('newTask'); self.new.setProperty('active',True); self.new.clicked.connect(self.open_new_task); side.addWidget(self.new)
        self.nav=QListWidget(); self.nav.setObjectName('navigation')
        self.nav.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.nav.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        for title in ['◉  助理','◇  专家·技能·连接器','◷  定时任务','▤  资料库']:
            item=QListWidgetItem(title); item.setSizeHint(QSize(180,37)); self.nav.addItem(item)
        self.nav.setFixedHeight(148); self.nav.currentRowChanged.connect(self.navigate); side.addWidget(self.nav)
        discover=QPushButton('▦  发现                         ›'); discover.setObjectName('navAction'); discover.clicked.connect(self.show_discover_menu); self.discover_button=discover; side.addWidget(discover)
        recent_header=QHBoxLayout(); recent_label=QLabel('最近'); recent_label.setObjectName('muted'); recent_header.addWidget(recent_label); recent_header.addStretch(1)
        self.refresh=QPushButton('↻'); self.refresh.setFixedWidth(34); self.refresh.setToolTip('刷新历史'); self.refresh.clicked.connect(self.refresh_history); recent_header.addWidget(self.refresh); side.addLayout(recent_header)
        self.sessions=QListWidget(); self.sessions.setObjectName('recent'); self.sessions.currentItemChanged.connect(self.select_session); side.addWidget(self.sessions,1)
        groups=QLabel('分组 · 待接入'); groups.setObjectName('muted'); side.addWidget(groups)
        self.identity=QLabel(''); self.identity.setTextFormat(Qt.TextFormat.PlainText); self.identity.setWordWrap(True); side.addWidget(self.identity)
        self.profile=QPushButton('◉  个人设置     ···'); self.profile.setObjectName('profile'); self.profile.clicked.connect(self.open_profile); side.addWidget(self.profile)
        outer.addWidget(sidebar)
        self.work_pages=QStackedWidget(); self.work_pages.setObjectName('workspace'); outer.addWidget(self.work_pages,1); self.work_pages.currentChanged.connect(self.update_home_highlight)
        self.task_tabs=QTabWidget(); self.task_tabs.tabBar().hide(); self.work_pages.addWidget(self.task_tabs)
        body=QWidget(); content=QVBoxLayout(body); content.setContentsMargins(26,20,26,18); content.setSpacing(12)
        self.heading=QLabel('新会话'); self.heading.setTextFormat(Qt.TextFormat.PlainText); self.heading.setObjectName('sectionTitle'); content.addWidget(self.heading); self.heading.hide()
        self.home_panel=QWidget(); self.home_panel.setObjectName('homePanel'); home=QVBoxLayout(self.home_panel); home.setSpacing(15)
        home.addStretch(1)
        welcome=QLabel('Tongyu，我帮你'); welcome.setObjectName('homeTitle'); welcome.setAlignment(Qt.AlignmentFlag.AlignCenter); home.addWidget(welcome)
        chips=QHBoxLayout(); chips.addStretch(1)
        for title,prompt in [('创作文档','请帮我起草一份结构化工作方案。'),('分析数据','请制定一份数据分析计划。'),('代码开发','请帮我设计一个 Python 项目的实现方案。'),('科研助手','请帮我设计科研任务的调研和实验方案。')]:
            b=QPushButton(title); b.setObjectName('chip'); b.clicked.connect(lambda checked=False,t=prompt:self.input.setPlainText(t)); chips.addWidget(b)
        chips.addStretch(1); home.addLayout(chips); content.addWidget(self.home_panel,1)
        self.output=MarkdownView(); self.output.setObjectName('conversation'); content.addWidget(self.output,5); self.output.hide()
        composer=QFrame(); composer.setObjectName('composer'); composer.setMaximumWidth(900); composer.setSizePolicy(QSizePolicy.Policy.Expanding,QSizePolicy.Policy.Preferred)
        comp=QVBoxLayout(composer); comp.setContentsMargins(12,8,12,10)
        self.input=QPlainTextEdit(); self.input.setPlaceholderText('今天帮你做些什么？ 可选择专家团或技能执行任务'); self.input.setFixedHeight(112); comp.addWidget(self.input)
        row=QHBoxLayout(); self.button(row,'＋ 资料',lambda:self.open_library()); self.button(row,'专家 / 专家团',lambda:self.select_navigation(1)); self.button(row,'团队协作',self.open_team_task)
        row.addStretch(1); self.model_label=QLabel(''); self.model_label.setObjectName('muted'); row.addWidget(self.model_label)
        self.send=QPushButton('发送'); self.send.setObjectName('primary'); self.send.clicked.connect(self.send_message); row.addWidget(self.send); comp.addLayout(row)
        center=QHBoxLayout(); center.addStretch(1); center.addWidget(composer,8); center.addStretch(1); content.addLayout(center)
        self.suggestions=QWidget(); suggestions=QVBoxLayout(self.suggestions); suggestions.setContentsMargins(0,5,0,0); suggestions.setSpacing(7)
        for text in ['整理资料并生成研究报告','设计一个基于 PyTorch 的实验方案','制定 Python 项目测试计划']:
            b=QPushButton(text+'  ↗'); b.setObjectName('quickTask'); b.clicked.connect(lambda checked=False,t=text:self.input.setPlainText(t)); suggestions.addWidget(b,alignment=Qt.AlignmentFlag.AlignLeft)
        srow=QHBoxLayout(); srow.addStretch(1); srow.addWidget(self.suggestions,8); srow.addStretch(1); content.addLayout(srow)
        self.home_spacer=QWidget(); content.addWidget(self.home_spacer,2)
        self.detail=QLabel('云端会话历史'); self.detail.setObjectName('muted'); self.detail.setAlignment(Qt.AlignmentFlag.AlignCenter); content.addWidget(self.detail)
        self.task_tabs.addTab(body,'对话')
        task_page=QWidget(); task_layout=QVBoxLayout(task_page); task_layout.setContentsMargins(26,20,26,18)
        top=QHBoxLayout(); title=QLabel('团队协作'); title.setObjectName('sectionTitle'); top.addWidget(title); top.addStretch(1); self.button(top,'返回对话',self.return_chat); task_layout.addLayout(top)
        info=QLabel('云端多智能体文本任务 · 不自动执行本地命令'); info.setWordWrap(True); info.setObjectName('muted'); task_layout.addWidget(info)
        self.task_input=QPlainTextEdit(); self.task_input.setPlaceholderText('描述交给专家团的任务'); self.task_input.setMaximumHeight(110); task_layout.addWidget(self.task_input)
        controls=QHBoxLayout(); self.task_team=QComboBox(); self.task_team.addItem('自动团队编排',None); controls.addWidget(self.task_team,2)
        self.task_skill=QComboBox(); self.task_skill.addItem('不指定技能',None); controls.addWidget(self.task_skill,1); self.button(controls,'刷新能力',self.load_features)
        self.task_submit=QPushButton('提交任务'); self.task_submit.setObjectName('primary'); self.task_submit.clicked.connect(self.submit_task); controls.addWidget(self.task_submit); task_layout.addLayout(controls)
        self.task_library=QLineEdit(); self.task_library.setPlaceholderText('可选：资料库检索关键词（显式授权）'); task_layout.addWidget(self.task_library)
        task_row=QHBoxLayout(); self.task_id_input=QLineEdit(); self.task_id_input.setPlaceholderText('任务 ID'); task_row.addWidget(self.task_id_input,1)
        self.task_refresh=self.button(task_row,'查询',self.query_task); self.task_cancel=self.button(task_row,'取消任务',self.cancel_task); self.task_recent=self.button(task_row,'最近任务',self.recent_tasks); task_layout.addLayout(task_row)
        self.task_output=MarkdownView(); task_layout.addWidget(self.task_output,1); self.task_tabs.addTab(task_page,'团队协作')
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
        self.clear_navigation(); self.work_pages.setCurrentIndex(0); self.task_tabs.setCurrentIndex(0)

    def open_new_task(self):
        if self.busy or not self.logged_in:return
        self.return_chat(); self.start_draft()

    def open_team_task(self):
        self.clear_navigation(); self.work_pages.setCurrentIndex(0); self.task_tabs.setCurrentIndex(1)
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

    def show_discover_menu(self):
        menu=QMenu(self)
        menu.addAction('项目任务 / 团队协作',self.open_team_task)
        menu.addAction('个人资料库',self.open_library)
        menu.addAction('本地工具',self.open_local_tools)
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
            parts.append('### '+who+'\n\n'+msg['content'])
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
        bar=QHBoxLayout(); self.button(bar,'本地工具与设备联调',self.open_local_tools); bar.addStretch(1); l.addLayout(bar)
        l.addStretch(1)
        self.assistant_input=QPlainTextEdit(); self.assistant_input.setPlaceholderText('今天帮你做些什么？'); self.assistant_input.setMaximumHeight(140); l.addWidget(self.assistant_input)
        r=QHBoxLayout(); r.addStretch(1); b=self.button(r,'发送给本地助理',self.assistant_send); b.setObjectName('primary'); l.addLayout(r)
        # 2. Exactly three primary tabs: experts, skills, connectors.
        l=self.feature_page('专家 · 技能 · 连接器','公共能力共享；个人配置、任务、资料及记忆独立。')
        self.capability_tabs=QTabWidget(); l.addWidget(self.capability_tabs,1)
        page=QWidget(); v=QVBoxLayout(page); v.setContentsMargins(0,8,0,0)
        tools=QHBoxLayout(); self.expert_search=QLineEdit(); self.expert_search.setPlaceholderText('搜索专家或专家团'); tools.addWidget(self.expert_search,1); self.button(tools,'我的专家',lambda:self.expert_tabs.setCurrentIndex(2)); self.button(tools,'刷新',self.load_features); v.addLayout(tools)
        self.team_banners=QHBoxLayout(); v.addLayout(self.team_banners)
        self.expert_tabs=QTabWidget(); v.addWidget(self.expert_tabs,1)
        w=QWidget(); vl=QVBoxLayout(w); vl.setContentsMargins(0,8,0,0); self.expert_list=CardList(); vl.addWidget(self.expert_list,1)
        self.expert_instruction=QLineEdit(); self.expert_instruction.setPlaceholderText('输入任务，交给选中的公共专家'); vl.addWidget(self.expert_instruction)
        r=QHBoxLayout(); self.button(r,'直接使用专家',self.run_public_expert).setObjectName('primary'); self.button(r,'复制为我的专家',self.install_expert); vl.addLayout(r); self.expert_tabs.addTab(w,'专家')
        w=QWidget(); vl=QVBoxLayout(w); vl.setContentsMargins(0,8,0,0); self.team_list=CardList(); vl.addWidget(self.team_list,1)
        hint=QLabel('选中专家团后提交任务。系统根据任务动态选择团内成员。'); hint.setWordWrap(True); hint.setObjectName('muted'); vl.addWidget(hint)
        self.button(vl,'使用选中专家团',self.use_team).setObjectName('primary'); self.expert_tabs.addTab(w,'专家团')
        w=QWidget(); vl=QVBoxLayout(w); vl.setContentsMargins(0,8,0,0); self.employee_list=CardList(); vl.addWidget(self.employee_list,1)
        self.employee_list.currentItemChanged.connect(self.show_employee)
        self.employee_name=QLineEdit(); self.employee_name.setPlaceholderText('私人专家名称'); vl.addWidget(self.employee_name)
        self.employee_prompt=QPlainTextEdit(); self.employee_prompt.setPlaceholderText('岗位、职责、提示词'); self.employee_prompt.setMaximumHeight(90); vl.addWidget(self.employee_prompt)
        self.employee_enabled=QCheckBox('启用此专家'); self.employee_enabled.setChecked(True); vl.addWidget(self.employee_enabled)
        r=QHBoxLayout(); self.button(r,'创建私人专家',lambda:self.save_employee(True)); self.button(r,'保存选中专家',lambda:self.save_employee(False)); vl.addLayout(r)
        self.employee_instruction=QLineEdit(); self.employee_instruction.setPlaceholderText('交给选中的专家执行的任务'); vl.addWidget(self.employee_instruction)
        self.button(vl,'交给该专家执行',self.run_employee).setObjectName('primary'); self.expert_tabs.addTab(w,'我的专家')
        self.expert_search.textChanged.connect(self.filter_experts); self.capability_tabs.addTab(page,'专家')
        for title,attr,callback,action,description in [('技能','skill_list',self.use_skill,'使用选中技能','当前公共文本技能 · 安装外部技能待接入'),('连接器','connector_list',self.use_connector,'打开选中连接器','实际可用能力及授权状态 · 外部 MCP 待接入')]:
            w=QWidget(); vl=QVBoxLayout(w); vl.setContentsMargins(0,8,0,0); r=QHBoxLayout(); query=QLineEdit(); query.setPlaceholderText('搜索'+title); r.addWidget(query,1); self.button(r,'刷新',self.load_features); vl.addLayout(r)
            hint=QLabel(description); hint.setObjectName('muted'); vl.addWidget(hint)
            ls=CardList(); setattr(self,attr,ls); setattr(self,attr+'_search',query); query.textChanged.connect(ls.filter_text); vl.addWidget(ls,1); self.button(vl,action,callback).setObjectName('primary'); self.capability_tabs.addTab(w,title)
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
        self.button(l,'导出个人数据（JSONL）',self.export_personal).setObjectName('primary')
        l.addWidget(QLabel('账号与设备')); self.disconnect_button=self.button(l,'断开连接',self.disconnect); self.logout_button=self.button(l,'退出登录',self.logout); l.addStretch(1)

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

    def filter_experts(self,text):
        for ls in (self.expert_list,self.team_list,self.employee_list):ls.filter_text(text)

    def fill_banners(self,teams,names):
        while self.team_banners.count():
            w=self.team_banners.takeAt(0).widget()
            if w:w.deleteLater()
        for team in teams[:3]:
            b=QPushButton(team['name'][:22]+'\n'+str(len(team['members']))+' 名候选成员\n使用专家团  ›')
            b.setObjectName('teamBanner'); b.setMinimumHeight(84); b.clicked.connect(lambda checked=False,aid=team['id']:self.choose_team(aid)); self.team_banners.addWidget(b,1)

    def choose_team(self,aid):
        idx=self.task_team.findData(aid)
        if idx<0:
            self.statusBar().showMessage('专家团未同步，请刷新后重试。');return
        self.clear_navigation(); self.work_pages.setCurrentIndex(0);self.task_tabs.setCurrentIndex(1);self.task_team.setCurrentIndex(idx)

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
        self.fill_cards(self.expert_list,caps.get('experts',[]),lambda a:a['prompt'],lambda a:'公共专家 · V'+str(a.get('catalog_version','?')))
        self.fill_cards(self.team_list,caps.get('teams',[]),lambda a:' · '.join(names.get(x,x) for x in a['members']),lambda a:'专家团 · '+str(len(a['members']))+' 名候选成员')
        self.fill_banners(caps.get('teams',[]),names)
        self.fill_cards(self.skill_list,caps.get('skills',[]),lambda a:a['description'],lambda a:'公共技能 · 可用')
        labels={'available':'可用','approval_required':'需要授权','not_implemented':'待接入'}
        self.fill_cards(self.connector_list,caps.get('connectors',[]),lambda a:a['description'],lambda a:labels.get(a['status'],a['status']))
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
        if self.task_active:
            self.statusBar().showMessage('已有监控任务，请先查看或取消。');return
        if not a or not a['enabled'] or not task or self.busy: return
        if QMessageBox.question(self,'确认','将任务交给该助理（正式环境消耗模型额度）？')!=QMessageBox.StandardButton.Yes: return
        self.submit('task_submit',lambda:self.client.api.create_job(task,employee_id=a['id']),'提交专家任务…')

    def install_expert(self,widget=None):
        if not isinstance(widget,QListWidget): widget=self.expert_list
        a=self.item_data(widget)
        if not a: return
        aid='agent_'+uuid.uuid4().hex[:12]
        self.mutate_refresh(lambda api:api.put_agent(aid,a['name'],a['prompt'],True),'复制私人专家')

    def run_public_expert(self):
        a=self.item_data(self.expert_list); task=self.expert_instruction.text().strip()
        if self.task_active:
            self.statusBar().showMessage('已有监控任务，请先查看或取消。');return
        if not a or not task or self.busy:return
        if QMessageBox.question(self,'确认','使用共享专家完成任务？正式环境消耗模型额度。')!=QMessageBox.StandardButton.Yes:return
        self.submit('task_submit',lambda:self.client.api.create_job(task,employee_id=a['id']),'提交专家任务…')

    def use_team(self):
        a=self.item_data(self.team_list)
        if a:self.choose_team(a['id'])

    def use_skill(self):
        a=self.item_data(self.skill_list)
        if a:
            idx=self.task_skill.findData(a['id'])
            if idx<0:self.statusBar().showMessage('技能未同步，请刷新后重试。');return
            self.clear_navigation(); self.work_pages.setCurrentIndex(0); self.task_tabs.setCurrentIndex(1); self.task_skill.setCurrentIndex(idx)

    def use_connector(self):
        a=self.item_data(self.connector_list)
        if not a:return
        if a['id']=='library.search':self.open_library()
        elif a['id']=='workspace.read_text':self.open_local_tools()
        else: QMessageBox.information(self,'连接器','尚未接入外部 MCP 服务。')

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
        for widget in (self.employee_list,self.expert_list,self.team_list,self.skill_list,self.connector_list,self.schedule_list,self.note_list):widget.clear()
        for widget in (self.employee_name,self.employee_prompt,self.employee_instruction,self.expert_instruction,self.schedule_instruction,self.note_query,self.note_title,self.note_content,self.task_library,self.assistant_input,self.expert_search,self.skill_list_search,self.connector_list_search):widget.clear()
        self.employee_enabled.setChecked(True);self.task_skill.clear();self.task_skill.addItem('不指定技能',None)
        self.schedule_agent.clear();self.schedule_agent.addItem('自动团队编排',None)
        self.task_team.clear();self.task_team.addItem('自动团队编排',None)
        self.schedule_team.clear();self.schedule_team.addItem('不指定专家团',None)
        self.fill_banners([],{}); self.schedule_editor.hide(); self.schedule_list.hide(); self.schedule_empty.show(); self.library_pages.setCurrentIndex(0); self.clear_navigation(); self.work_pages.setCurrentIndex(0)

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
        self.submit('login', lambda: self.client.connect(settings, username, password, ssh_password, remember, automatic, register), '正在连接云端并验证账号…')

    def set_sessions(self, items, selected=None):
        self.sessions.blockSignals(True)
        self.sessions.clear()
        target = None
        for item in items:
            li = QListWidgetItem(item.get('title') or '未命名会话'); li.setData(Qt.ItemDataRole.UserRole, item['id']); self.sessions.addItem(li)
            if item['id'] == selected:
                target = li
        if target is not None:
            self.sessions.setCurrentItem(target)
        self.sessions.blockSignals(False)

    def select_session(self, current, previous):
        if current is None or self.busy:
            return
        self.return_chat()
        sid = current.data(Qt.ItemDataRole.UserRole)
        self.session_id = None
        self.render_timer.stop(); self._messages=[]; self.output.clear()
        self.submit('history', lambda: self.client.api.history(sid), '正在读取会话…')

    def refresh_history(self):
        sid = self.session_id
        self.submit('refresh', lambda: (self.client.api.sessions(), self.client.api.history(sid) if sid else None), '正在同步云端历史…')

    def new_session(self):
        title=' '.join((self._pending_message or '新会话').split())[:40]
        def create():
            sid = self.client.api.create_session(title)
            return self.client.api.sessions(), self.client.api.history(sid)
        self.submit('refresh', create, '正在创建会话…')

    def start_draft(self):
        # Do not create an empty server session merely by opening the home page.
        self.session_id=None; self.render_timer.stop(); self._messages=[]; self._pending_message=None
        self.sessions.blockSignals(True); self.sessions.setCurrentRow(-1); self.sessions.blockSignals(False)
        self.output.clear(); self.input.clear(); self.heading.setText('新任务'); self.set_home(True); self.detail.setText('当前任务将在首次发送后保存到云端'); self.send.setEnabled(self.logged_in and not self.busy)

    def render_history(self, history):
        self.session_id=history['session_id']; self.heading.setText(history.get('title','会话'))
        self.render_timer.stop(); self._messages=[dict(role=m['role'],content=m['content']) for m in history['messages']]
        self.set_home(not self._messages); self.output.clear(); self.render_conversation()
        self.output.verticalScrollBar().setValue(self.output.verticalScrollBar().maximum())
        label='离线内存' if getattr(self.client.api,'is_demo',False) else '云端已保存'
        self.detail.setText(f"{label} {history['turns']} 轮对话"+(' · 仅展示最近记录' if history.get('truncated') else ''))

    @Slot(str)
    def append_delta(self,text):
        if not self._messages or self._messages[-1]['role']!='assistant':return
        self._messages[-1]['content']+=text
        if not self.render_timer.isActive():self.render_timer.start()

    def send_message(self):
        text=self.input.toPlainText().strip(); sid=self.session_id
        if not self.logged_in or not text or self.busy:return
        if len(text)>20000:
            self.statusBar().showMessage('消息最多 20000 字符');return
        if not sid:
            # Create the session once, then send once after a successful response.
            self._pending_message=text; self.new_session(); return
        self.set_home(False); self.input.clear(); self._messages.extend([{'role':'user','content':text},{'role':'assistant','content':''}]); self.render_conversation(); self.detail.setText('生成中…')
        self.submit('stream',lambda:self.client.api.stream(sid,text,self.bus.delta.emit),'正在接收云端回答…')

    def submit_task(self):
        text = self.task_input.toPlainText().strip()
        if not text or self.busy:
            return
        if self.task_active:
            QMessageBox.information(self, 'Tongyu', '请先等待或取消当前监控任务。'); return
        if len(text) > 20000:
            self.statusBar().showMessage('任务描述最多 20000 字符'); return
        demo = getattr(self.client.api, 'is_demo', False)
        if self.task_team.currentIndex()<0 or self.task_skill.currentIndex()<0:
            QMessageBox.warning(self,'确认任务','所选专家团或技能不可用，请重新选择。');return
        target=self.task_team.currentText()
        prompt = '提交离线模拟任务？' if demo else '执行模式：'+target+'\n将调用云端模型；正式环境消耗 Qwen API 额度。继续？'
        if QMessageBox.question(self, '确认任务', prompt) != QMessageBox.StandardButton.Yes:
            return
        skill=self.task_skill.currentData(); query=self.task_library.text().strip() or None; team=self.task_team.currentData()
        self.submit('task_submit', lambda: self.client.api.create_job(text,skill_id=skill,library_query=query,team_id=team) if (skill or query or team) else Workflow(self.client.api).submit(text), '提交任务中…')

    def query_task(self):
        tid=self.task_id_input.text().strip()
        if not tid or self.busy:return
        self.task_timer.stop(); self._task_generation+=1
        self.submit('task_status',lambda:Workflow(self.client.api).inspect(tid),'查询任务中…')

    def poll_task(self):
        # Background polling must never toggle the enabled state of the whole UI.
        # Use the same serial network worker, and ignore stale replies after a user action.
        if not (self.logged_in and self.task_active and not self.busy and not self.poll_inflight and self.task_id):return
        tid=self.task_id; generation=self._task_generation; api=self.client.api; self.poll_inflight=True
        def job():
            try:result=Workflow(api).inspect(tid); error=None
            except (BrainError,ConnectionErrorSafe) as exc:result=None; error=str(exc)
            except Exception as exc:result=None; error='查询失败：'+type(exc).__name__
            self.bus.result.emit('task_poll',(generation,tid,result,error))
        self.pool.submit(job)

    def cancel_task(self):
        tid=self.task_id_input.text().strip()
        if not tid or self.busy:return
        if QMessageBox.question(self,'确认取消','取消此云端任务？已消耗的模型额度无法撤回。')!=QMessageBox.StandardButton.Yes:return
        self.task_timer.stop(); self._task_generation+=1
        self.submit('task_cancel',lambda:Workflow(self.client.api).cancel(tid),'正在取消任务…')

    def recent_tasks(self):
        self.submit('task_recent',lambda:Workflow(self.client.api).recent(),'获取任务列表…')

    def render_task(self, task, update_id=True):
        self.task_id=task['task_id']
        if update_id and self.task_id_input.text()!=self.task_id:self.task_id_input.setText(self.task_id)
        translated={'queued':'排队中','planning':'规划中','running':'执行中','succeeded':'已完成','failed':'失败','cancelled':'已取消','cancelling':'取消中','interrupted':'已中断'}
        status=task['status']; lines=['## 任务执行进度','任务 ID：`'+self.task_id+'`','状态：**'+translated.get(status,status)+'**（'+status+'）','']
        steps=task.get('steps',[])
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
        self.task_active=status in ACTIVE
        if self.task_active:
            if not self.task_timer.isActive():self.task_timer.start()
        else:self.task_timer.stop()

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
        self.task_timer.stop(); self.task_active=False; self.task_id=None; self._task_generation+=1; self._last_task_text=None
        self.render_timer.stop(); self._messages=[]; self._pending_message=None; self._agent_names={}
        self.task_id_input.clear(); self.task_input.clear(); self.task_output.clear(); self.local_output.clear()
        self.logged_in = False; self.session_id = None
        self.reset_features()
        self.sessions.blockSignals(True); self.sessions.clear(); self.sessions.blockSignals(False)
        self.output.clear(); self.set_home(True); self.input.clear(); self.identity.clear(); self.model_label.clear(); self.heading.setText('请选择或新建会话'); self.detail.setText('云端会话历史')
        self.pages.setCurrentWidget(self.login_page)

    def disconnect(self):
        self.submit('disconnect', self.client.disconnect, '正在断开…')

    def logout(self):
        self.submit('logout', self.client.logout, '正在退出…')

    @Slot(str, object)
    def on_result(self, name, result):
        if name=='task_poll':
            self.poll_inflight=False
            generation,tid,task,error=result
            if not self.logged_in or self.busy or generation!=self._task_generation or tid!=self.task_id:return
            if error:
                # Keep the active task protected from accidental duplicate submission.
                self.task_timer.stop(); self.statusBar().showMessage(error+'；请手动查询任务，不会自动重发。');return
            self.render_task(task,update_id=False); return
        self.set_busy(False, '就绪')
        if name == 'features':
            self.render_features(result); return
        if name == 'note_view':
            self.note_title.setText(result['title']); self.note_content.setPlainText(result['content']); return
        if name == 'export':
            QMessageBox.information(self,'数据导出',f'已保存 {result} 条 JSONL 记录。请妥善保管个人数据。'); return
        if name == 'login':
            self.logged_in = True
            self.work_pages.setCurrentIndex(0); self.task_tabs.setCurrentIndex(0)
            self.identity.setText(result['identity']['username'] + '  ·  ' + result['health']['model']); self.model_label.setText(result['health']['model'])
            self.pages.setCurrentWidget(self.chat_page); self.set_sessions(result['items']); self.start_draft()
            self.statusBar().showMessage(result['warning'] or ('已连接 · 旧版 Brain 仅支持原有对话与任务，扩展功能需 V0.5.0' if result['health']['version']=='0.3.0' else '已连接'))
        elif name == 'history':
            self.render_history(result); self.send.setEnabled(True)
        elif name == 'refresh':
            items, history = result
            self.set_sessions(items, history['session_id'] if history else None)
            if history:
                self.render_history(history); self.send.setEnabled(True)
                if self._pending_message is not None:
                    text=self._pending_message; self._pending_message=None; self.input.setPlainText(text); self.send_message()
        elif name == 'stream':
            self.render_timer.stop()
            if self._messages and self._messages[-1]['role']=='assistant':self._messages[-1]['content']=result.get('answer',self._messages[-1]['content'])
            self.render_conversation()
            if result['complete'] and getattr(self.client.api, 'is_demo', False):
                self.detail.setText('离线演示 · 仅内存保存')
            elif result['complete']:
                self.detail.setText(f"已保存 · {result['usage'].get('total_tokens', '?')} Token · {result.get('latency_ms', 0)/1000:.2f}s")
            else:
                self.detail.setText('本轮未完整保存，请刷新历史确认。')
        elif name == 'task_submit':
            self.clear_navigation(); self.work_pages.setCurrentIndex(0); self.task_tabs.setCurrentIndex(1)
            self._task_generation+=1; self._last_task_text=None
            self.task_id=result; self.task_id_input.setText(result); self.task_active=True
            self.task_output.render('## 已提交任务\n任务 ID：`'+result+'`\n\n等待云端状态（不会自动重复提交）')
            self.task_timer.start()
        elif name == 'task_status':
            self.render_task(result)
        elif name == 'task_cancel':
            self.task_id = result['task_id']; self.task_id_input.setText(self.task_id)
            self.task_active = result['status'] in ACTIVE
            self._last_task_text=None; self.task_output.render('取消请求返回：'+result['status'])
            if self.task_active:
                self.task_timer.start()
        elif name == 'task_recent':
            labels=[f"{t['id']} · {t['status']}" for t in result]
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
        if name == 'stream':
            self.render_timer.stop()
            if self._messages and self._messages[-1]['role']=='assistant':self._messages[-1]['content']+='\n\n[生成中断或状态未确认，请刷新历史；不会自动重发。]'
            self.render_conversation()
            self.detail.setText('本轮状态未确认')
        if name == 'history':
            self.session_id = None; self.send.setEnabled(False)
        if name=='refresh':self._pending_message=None
        if name.startswith('task_'):
            self.task_timer.stop(); self._last_task_text=None
            # If submission failed ambiguously, require explicit recent-task lookup before retry.
            if name=='task_submit':self.task_active=True
            self.task_output.render('状态未确认：'+message+'。请查询最近任务，不要重复提交。')
        if name == 'local_read':
            self.local_output.setPlainText(message)
        if name == 'login':
            self.clear_chat()
        QMessageBox.warning(self, 'Tongyu', message)

    def closeEvent(self, event):
        if self.busy or self.poll_inflight:
            self.statusBar().showMessage('当前请求尚未结束。请在返回结果后关闭。')
            event.ignore(); return
        self.task_timer.stop()
        self.client.disconnect()
        self.pool.shutdown(wait=False, cancel_futures=True)
        event.accept()


def main():
    app = QApplication(sys.argv)
    app.setApplicationName('Tongyu Desktop')
    app.setStyleSheet(STYLE)
    window = Window(); window.show()
    return app.exec()
