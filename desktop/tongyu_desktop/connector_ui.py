"""WorkBuddy-inspired connector market and local browser authorization UI."""
from PySide6.QtCore import Qt, QSize, QTimer, QByteArray
from PySide6.QtGui import QPixmap, QPainter
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (QApplication,QFrame,QGridLayout,QHBoxLayout,QLabel,
    QPushButton,QScrollArea,QSizePolicy,QVBoxLayout,QWidget)
from .auth_session import AuthSession, auth_log, open_authorization_browser

# Local original vector illustrations; no network requests or unofficial brand assets.
ICONS={
 'feishu.cli': ('#ecf6ff','<path fill="#08bfa7" d="M7 7h21l12 10-10 6z"/><path fill="#3482f6" d="M7 7v20a18 18 0 0 0 33 10l6-12-16-2-11 9z"/><path fill="#1753ba" d="M30 23l16-9-6 11-6 7z"/>'),
 'library.search': ('#eaf8ef','<path fill="#29a074" d="M10 9h12l5 5h15v28H10z"/><path fill="none" stroke="white" stroke-width="2.4" stroke-linecap="round" d="M16 22h20m-20 7h20m-20 7h13"/>'),
 'workspace.read_text': ('#eaf3ff','<path fill="#4087d5" d="M6 13h17l5 5h18v23H6z"/><path fill="none" stroke="white" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" d="M20 26l-5 5 5 5m12-10 5 5-5 5m-5-12-2 14"/>'),
 'mcp': ('#f0edf8','<g fill="none" stroke="#8976b1" stroke-width="3" stroke-linecap="round" stroke-linejoin="round"><path d="M17 32l-4 4a6 6 0 0 0 8 8l12-12a6 6 0 0 0 0-8"/><path d="M35 20l4-4a6 6 0 0 0-8-8L19 20a6 6 0 0 0 0 8"/><path d="M21 31l10-10"/></g>'),
}
TEXT={
 'feishu.cli': ('飞书','飞书官方 CLI · 文档、表格、消息、日程及协同工具','办公协同','个人 OAuth'),
 'library.search': ('个人资料库','检索个人账号中的文本资料及笔记','知识管理','云端检索'),
 'workspace.read_text': ('本地工作区','访问经授权的文件夹，按需读取代码和文档','开发工具','本地执行'),
 'mcp': ('外部 MCP','接入外部工具服务，当前尚未开放','扩展能力','待接入'),
}


from .brand_icons600 import BRAND_ICONS

def connector_icon(key):
    bg,body=BRAND_ICONS.get(key,ICONS.get(key,ICONS['mcp']))
    svg=f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 52 52"><rect width="52" height="52" rx="13" fill="{bg}"/>{body}</svg>'
    pix=QPixmap(92,92);pix.fill(Qt.GlobalColor.transparent)
    painter=QPainter(pix);QSvgRenderer(QByteArray(svg.encode('utf-8'))).render(painter);painter.end();pix.setDevicePixelRatio(2)
    return pix


class ConnectorGrid(QScrollArea):
    def __init__(self,action):
        super().__init__();self.action=action;self.items=[];self.cards=[];self.query='';self.category='全部';self.columns=0;self.state='idle';self.identity=None
        self.setWidgetResizable(True);self.setFrameShape(QFrame.Shape.NoFrame);self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.inner=QWidget();self.inner.setObjectName('connectorContent');self.setWidget(self.inner)
        self.grid=QGridLayout(self.inner);self.grid.setContentsMargins(1,5,5,8);self.grid.setSpacing(14);self.grid.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.empty=QLabel('暂无匹配连接器');self.empty.setObjectName('muted');self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter);self.empty.setMinimumHeight(120);self.grid.addWidget(self.empty,0,0)
        self.setStyleSheet('''QWidget#connectorContent {background:#fcfefe;}
            QFrame#connectorCard {background:#ffffff;border:1px solid #e0ebf1;border-radius:13px;}
            QFrame#connectorCard:hover {border:1px solid #a9d6ef;background:#f9fcff;}
            QLabel#connectorName {font-size:16px;font-weight:600;color:#17394b;background:transparent;}
            QLabel#connectorDescription {font-size:12px;color:#788b97;background:transparent;}
            QLabel#connectorState {font-size:11px;color:#6f8694;background:transparent;}
            QPushButton#connectorPlus {background:#e1f1fa;color:#25648a;border:0;border-radius:8px;font-size:21px;font-weight:500;padding:0;}
            QPushButton#connectorPlus:hover {background:#bde2f5;}
            QPushButton#connectorPlus:disabled {background:#edf1f3;color:#99a9b1;}
            QPushButton#connectorUse {background:#eaf4fa;color:#24658a;border:0;border-radius:6px;padding:5px 10px;font-size:12px;}
            QPushButton#connectorUse:hover {background:#d3eaf8;}
            QPushButton#connectorManage {background:transparent;color:#718794;border:0;padding:5px 8px;font-size:11px;}
            QPushButton#connectorManage:hover {color:#24658a;}
        ''')

    def set_items(self,items):
        ordered=sorted((dict(x) for x in items),key=lambda x:({'feishu.cli':0,'library.search':1,'workspace.read_text':2,'mcp':3}.get(x.get('id'),10),str(x.get('name',''))))
        if self.items==ordered:self.refresh_state();return
        self.items=ordered
        for card,*_ in self.cards:self.grid.removeWidget(card);card.hide();card.deleteLater()
        self.cards=[self.make_card(x) for x in self.items];self.reflow();self.refresh_state()

    def clear(self):
        self.items=[]
        for card,*_ in self.cards:self.grid.removeWidget(card);card.hide();card.deleteLater()
        self.cards=[];self.query='';self.category='全部';self.state='idle';self.identity=None;self.reflow()

    def filter_text(self,query):self.query=query.strip().casefold();self.reflow()
    def filter_category(self,category):self.category=category;self.reflow()
    def column_count(self):return max(1,min(3,(max(1,self.viewport().width())+14)//310))
    def resizeEvent(self,event):
        super().resizeEvent(event)
        if hasattr(self,'grid') and self.column_count()!=self.columns:self.reflow()
    def reflow(self):
        cols=self.column_count();self.columns=cols;count=0;self.grid.removeWidget(self.empty)
        for i in range(3):self.grid.setColumnStretch(i,1 if i<cols else 0)
        for card,data,*_ in self.cards:
            self.grid.removeWidget(card);info=TEXT.get(data.get('id'),(data.get('name',''),data.get('description',''),data.get('category','扩展能力'),''))
            hay=' '.join(map(str,(*info,data.get('id',''),data.get('name',''),data.get('description','')))).casefold()
            show=(self.category=='全部' or (self.category=='已连接' and data.get('id')=='feishu.cli' and self.state=='connected') or self.category==info[2]) and all(x in hay for x in self.query.split())
            card.setVisible(show)
            if show:self.grid.addWidget(card,count//cols,count%cols);count+=1
        self.empty.setVisible(count==0)
        if not count:self.grid.addWidget(self.empty,0,0,1,cols)

    def make_card(self,data):
        cid=data['id'];title,description,category,meta=TEXT.get(cid,(data.get('name','连接器'),data.get('description',''),data.get('category','扩展能力'),''))
        card=QFrame();card.setObjectName('connectorCard');card.setMinimumHeight(126);card.setSizePolicy(QSizePolicy.Policy.Expanding,QSizePolicy.Policy.Fixed)
        v=QVBoxLayout(card);v.setContentsMargins(15,13,13,12);v.setSpacing(8)
        head=QHBoxLayout();head.setSpacing(12)
        logo=QLabel();logo.setFixedSize(46,46);logo.setAlignment(Qt.AlignmentFlag.AlignCenter);logo.setPixmap(connector_icon(cid));head.addWidget(logo)
        col=QVBoxLayout();col.setSpacing(5)
        name=QLabel(title);name.setTextFormat(Qt.TextFormat.PlainText);name.setObjectName('connectorName');col.addWidget(name)
        desc=QLabel(description);desc.setTextFormat(Qt.TextFormat.PlainText);desc.setWordWrap(True);desc.setObjectName('connectorDescription');col.addWidget(desc);head.addLayout(col,1)
        plus=QPushButton('＋');plus.setObjectName('connectorPlus');plus.setFixedSize(30,30);plus.setCursor(Qt.CursorShape.PointingHandCursor);plus.clicked.connect(lambda checked=False,d=data:self.action(d,'connect'));head.addWidget(plus,0,Qt.AlignmentFlag.AlignTop);v.addLayout(head)
        foot=QHBoxLayout();foot.setSpacing(6)
        status=QLabel(meta);status.setObjectName('connectorState');status.setTextFormat(Qt.TextFormat.PlainText);foot.addWidget(status,1)
        use=QPushButton('使用');use.setObjectName('connectorUse');use.clicked.connect(lambda checked=False,d=data:self.action(d,'use'));foot.addWidget(use)
        manage=QPushButton('断开');manage.setObjectName('connectorManage');manage.clicked.connect(lambda checked=False,d=data:self.action(d,'disconnect'));foot.addWidget(manage)
        if cid=='feishu.cli':
            details=QPushButton('能力 / 授权');details.setObjectName('connectorManage');details.clicked.connect(lambda checked=False,d=data:self.action(d,'details'));foot.addWidget(details)
        v.addLayout(foot)
        return card,data,status,plus,use,manage

    def set_feishu_state(self,state,identity=None):
        self.state=state;self.identity=identity;self.refresh_state()
        if self.category=='已连接':self.reflow()
    def refresh_state(self):
        for _,data,status,plus,use,manage in self.cards:
            cid=data['id'];available=data.get('status') in ('available','approval_required')
            if cid=='feishu.cli':
                connected=available and self.state=='connected';working=self.state=='connecting'
                status.setText(('● 已连接 · 部分授权 · ' if (self.identity or {}).get('authorization_partial') else '● 已连接 · ')+str((self.identity or {}).get('name',''))[:16] if connected else '◌ 正在授权…' if working else '个人 OAuth · '+('连接失败，可重试' if self.state=='error' else '未连接') if available else '服务端尚未开放')
                status.setStyleSheet('color:#168c78;' if connected else 'color:#bd8b29;' if working else '')
                plus.setText('✓' if connected else '…' if working else '＋');plus.setToolTip('已连接' if connected else '一键连接飞书（自动打开官方网页）');plus.setEnabled(available and not working and not connected)
                use.setVisible(connected);manage.setVisible(connected)
            else:
                status.setText((TEXT.get(cid,('','','',''))[3] or ('公开检索 · 未实测' if available else '待开发'))+(' · 可调用' if available else ''));status.setStyleSheet('')
                plus.setText('›' if available else '＋');plus.setToolTip('打开' if available else '尚未开放');plus.setEnabled(available)
                use.hide();manage.hide()


class AuthStatus:
    """Main-window status controls; no modal window or animated progress bar.

    The worker receives only AuthSession. All widgets and the timer belong to
    the GUI thread, and stay reachable while the central page is disabled.
    """
    def __init__(self, owner):
        self.owner = owner
        self.session = AuthSession()
        self.url = None
        self.done = False
        self.bar = owner.statusBar()
        self.panel = QWidget(self.bar)
        self.panel.setObjectName('feishuAuthStatus')
        self.panel.setStyleSheet('''QWidget#feishuAuthStatus {background:#f3f9fd;border:1px solid #c6dfed;border-radius:6px;}
            QLabel#feishuAuthText {color:#235d7b;font-size:12px;}
            QPushButton {font-size:12px;padding:4px 8px;min-height:20px;}
        ''')
        row = QHBoxLayout(self.panel)
        row.setContentsMargins(8, 3, 6, 3)
        row.setSpacing(6)
        self.message = QLabel('飞书 · 正在准备…')
        self.message.setObjectName('feishuAuthText')
        self.message.setTextFormat(Qt.TextFormat.PlainText)
        self.message.setWordWrap(True)
        row.addWidget(self.message, 1)
        self.open_button = QPushButton('打开授权网页')
        self.open_button.clicked.connect(self.open_url)
        self.open_button.setEnabled(False)
        row.addWidget(self.open_button)
        self.copy = QPushButton('复制链接')
        self.copy.clicked.connect(self.copy_url)
        self.copy.setEnabled(False)
        row.addWidget(self.copy)
        self.cancel_button = QPushButton('取消连接')
        self.cancel_button.clicked.connect(self.request_cancel)
        row.addWidget(self.cancel_button)
        self.bar.addPermanentWidget(self.panel, 1)
        self.panel.show()
        self.timer = QTimer(self.panel)
        self.timer.setInterval(150)
        self.timer.timeout.connect(self.drain)
        self.timer.start()
        auth_log('status_ready')

    def drain(self):
        if self.done:
            return
        for text, url in self.session.drain():
            self.message.setText('飞书 · ' + text)
            previous = self.url
            self.url = url
            self.open_button.setEnabled(bool(url))
            self.copy.setEnabled(bool(url))
            if url and url != previous:
                self.open_url()

    def open_url(self):
        if self.url and not self.done and not self.session.cancel.is_set():
            if not open_authorization_browser(self.url):
                self.message.setText('飞书 · 无法打开浏览器，请复制链接后打开。')

    def copy_url(self):
        if self.url and not self.done and not self.session.cancel.is_set():
            QApplication.clipboard().setText(self.url)

    def request_cancel(self):
        if self.done or self.session.cancel.is_set():
            return
        self.session.request_cancel()
        self.url = None
        self.open_button.setEnabled(False)
        self.copy.setEnabled(False)
        self.cancel_button.setEnabled(False)
        self.message.setText('飞书 · 正在取消连接…')

    def finish(self):
        if self.done:
            return
        self.done = True
        self.url = None
        self.timer.stop()
        self.panel.hide()
        self.bar.removeWidget(self.panel)
        self.panel.deleteLater()
        auth_log('status_finished')
