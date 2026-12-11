"""Native Qt, responsive compact skills marketplace, backed by actual Brain IDs.
No invented counts, fake plugins, executable skill installation or network assets.
"""
import json,os,tempfile,base64
from pathlib import Path
from PySide6.QtCore import Qt,QSize
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (QWidget,QFrame,QLabel,QPushButton,QHBoxLayout,QVBoxLayout,QGridLayout,QScrollArea,QSizePolicy,QLineEdit,QComboBox,QDialog,QListWidget,QListWidgetItem,QMessageBox)
from .market_art import HERO_ART

PALETTE={'科研学习':('#e5eefc','#496db4','research'),'技术工程':('#e4f3ea','#28876a','code'),'文档处理':('#f2eafa','#8661ad','edit'),'数据分析':('#e2f2fc','#287db4','library'),'协同办公':('#e1f5ed','#278568','team'),'效率工具':('#fff0d9','#b98331','skill')}

def label(text,style='muted',wrap=False):
    x=QLabel(str(text));x.setTextFormat(Qt.TextFormat.PlainText);x.setObjectName(style);x.setWordWrap(wrap);return x

def button(text,fn,kind='flat'):
    b=QPushButton(text);b.setObjectName(kind);b.clicked.connect(lambda checked=False:fn());return b


def hero_cards(owner,icon):
    """Actual clickable category links. No invented experts."""
    row=QHBoxLayout();row.setSpacing(14)
    specs=[('科研学习','#e0eee5',[('文献调研专家','literature-expert'),('科研专家团','research-team')]),('技术工程','#dcebf8',[('高级开发工程师','senior-dev-expert'),('编程专家团','coding-team')]),('学术写作','#ece8f9',[('学术论文润色专家','academic-polish-expert')]),('办公协同','#e1efe7',[('办公专家团','office-team')])]
    def pick(tid):
        p=owner._catalog_profiles.get(('team',tid)) or owner._catalog_profiles.get(('agent',tid))
        if p:owner.select_public_profile(p)
        else:owner.statusBar().showMessage('该专家尚未发布，请刷新公共目录。')
    for i,(title,bg,links) in enumerate(specs):
        card=QFrame();card.setObjectName('marketCard');card.setFixedHeight(204);card.setSizePolicy(QSizePolicy.Policy.Expanding,QSizePolicy.Policy.Fixed);v=QVBoxLayout(card);v.setContentsMargins(0,0,0,8);v.setSpacing(3)
        header=QFrame();header.setFixedHeight(94);header.setStyleSheet('QFrame {background:'+bg+';border:0;border-top-left-radius:12px;border-top-right-radius:12px;}');h=QHBoxLayout(header);h.setContentsMargins(12,0,0,0);h.setSpacing(1);t=label(title,'cardTitle');t.setStyleSheet('font-size:17px;font-weight:700;background:transparent;');h.addWidget(t,1)
        photo=QLabel();photo.setFixedSize(108,86);pix=QPixmap();pix.loadFromData(base64.b64decode(HERO_ART[i]));photo.setPixmap(pix.scaled(108,86,Qt.AspectRatioMode.KeepAspectRatioByExpanding,Qt.TransformationMode.SmoothTransformation));photo.setAlignment(Qt.AlignmentFlag.AlignCenter);h.addWidget(photo);v.addWidget(header)
        for name,tid in links:
            b=button(name+'  ›',lambda t=tid:pick(t));b.setStyleSheet('QPushButton{text-align:left;padding:5px 12px;color:#31586d;border:0;background:transparent;font-size:12px;} QPushButton:hover{background:#eaf4fa;}');v.addWidget(b)
        v.addStretch(1);row.addWidget(card,1)
    return row

class SkillMarket(QWidget):
    def __init__(self,owner,icon,search):
        super().__init__();self.owner=owner;self.icon=icon;self.search=search;self.items=[];self.installed=set();self.account_path=None;self.category='全部';self.only_installed=False;self.order='综合';self.columns=0
        main=QVBoxLayout(self);main.setContentsMargins(0,0,0,0);main.setSpacing(12)
        top=QHBoxLayout();top.addWidget(search,1);self.installed_button=button('已安装 (0)',self.toggle_installed,'chip');self.installed_button.setCheckable(True);top.addWidget(self.installed_button);top.addWidget(button('＋ 添加技能',self.add_dialog,'primary'));top.addWidget(button('刷新',owner.load_features));main.addLayout(top)
        self.scroll=QScrollArea();self.scroll.setWidgetResizable(True);self.scroll.setFrameShape(QFrame.Shape.NoFrame);self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff);main.addWidget(self.scroll,1)
        self.body=QWidget();self.scroll.setWidget(self.body);self.layout=QVBoxLayout(self.body);self.layout.setContentsMargins(0,2,5,8);self.layout.setSpacing(12)
        self.feature_heading=label('精选技能','sectionTitle');self.layout.addWidget(self.feature_heading);self.feature=QGridLayout();self.feature.setSpacing(12);self.layout.addLayout(self.feature)
        toolbar=QHBoxLayout();self.recommend=button('推荐',lambda:self.set_installed(False),'flat');self.mine=button('已安装',lambda:self.set_installed(True),'flat');toolbar.addWidget(self.recommend);toolbar.addWidget(self.mine);toolbar.addStretch();self.sort=QComboBox();self.sort.addItems(['综合','名称','已安装优先']);self.sort.currentTextChanged.connect(self.change_sort);toolbar.addWidget(self.sort);self.layout.addLayout(toolbar)
        filters=QHBoxLayout();self.filters=[]
        for name in ['全部','科研学习','技术工程','文档处理','数据分析','协同办公','效率工具']:
            b=button(name,lambda n=name:self.set_category(n),'chip');b.setCheckable(True);self.filters.append((name,b));filters.addWidget(b)
        filters.addStretch(1);self.layout.addLayout(filters)
        self.info=label('公共文本技能 · 安装到个人技能列表；实际工具需相应授权');self.layout.addWidget(self.info)
        self.cards=QGridLayout();self.cards.setSpacing(12);self.layout.addLayout(self.cards);self.layout.addStretch(1)
        self.search.textChanged.connect(self.filter_text);self.render()
    def _load(self):
        store=getattr(getattr(self.owner,'workspace',None),'store',None);p=store.directory/'market_skills.json' if store else None
        if self.account_path==p:return
        self.account_path=p;self.installed=set()
        if p:
            try:
                data=json.loads(p.read_text(encoding='utf-8'));self.installed={x for x in data if isinstance(x,str)} if isinstance(data,list) else set()
            except FileNotFoundError:self.installed={'outline','review'}
            except (OSError,ValueError):pass
    def _save(self):
        p=self.account_path
        if not p:return False
        temp=None
        try:
            p.parent.mkdir(parents=True,exist_ok=True)
            with tempfile.NamedTemporaryFile(mode='w',encoding='utf-8',dir=p.parent,delete=False) as f:
                temp=Path(f.name);json.dump(sorted(self.installed),f);f.flush();os.fsync(f.fileno())
            os.replace(temp,p);return True
        except OSError:self.owner.statusBar().showMessage('无法保存个人技能列表。');return False
        finally:
            if temp:temp.unlink(missing_ok=True)
    def set_items(self,items):
        self._load();self.items=[dict(x) for x in items if isinstance(x,dict) and x.get('id') and x.get('name')];self.render()
    def clear(self):
        self.items=[];self.account_path=None;self.installed=set();self.category='全部';self.only_installed=False;self.render()
    def filter_text(self,text):self.render()
    def set_category(self,cat):self.category=cat;self.render()
    def change_sort(self,text):self.order=text;self.render()
    def set_installed(self,flag):self.only_installed=flag;self.render()
    def toggle_installed(self):self.set_installed(not self.only_installed)
    def install(self,skill):
        self._load()
        if not self.account_path or not self.owner.logged_in or skill['id'] not in {x['id'] for x in self.items}:return
        old=set(self.installed);self.installed.add(skill['id'])
        if not self._save():self.installed=old
        self.render()
    def remove(self,skill):
        old=set(self.installed);self.installed.discard(skill['id'])
        if not self._save():self.installed=old
        self.render()
    def add_dialog(self):
        d=QDialog(self);d.setWindowTitle('添加公共技能');d.resize(600,500);v=QVBoxLayout(d);v.addWidget(label('从实际 Brain 技能目录添加到当前账号。不会安装第三方可执行代码。','muted',True));ls=QListWidget();v.addWidget(ls,1)
        for s in self.items:
            if s['id'] not in self.installed:
                it=QListWidgetItem(s['name']+' · '+s.get('description',''));it.setData(Qt.ItemDataRole.UserRole,s);ls.addItem(it)
        def add():
            it=ls.currentItem()
            if it:self.install(it.data(Qt.ItemDataRole.UserRole));d.accept()
        v.addWidget(button('添加选中技能',add,'primary'));d.exec()
    def make_card(self,s,featured=False):
        installed=s['id'] in self.installed;cat=s.get('category','效率工具');bg,fg,ic=PALETTE.get(cat,PALETTE['效率工具']);card=QFrame();card.setObjectName('marketCard');card.setFixedHeight(122);card.setSizePolicy(QSizePolicy.Policy.Expanding,QSizePolicy.Policy.Fixed);v=QVBoxLayout(card);v.setContentsMargins(13,12,12,10);v.setSpacing(6)
        r=QHBoxLayout();r.setSpacing(10);pic=QLabel();pic.setFixedSize(44,44);pic.setAlignment(Qt.AlignmentFlag.AlignCenter);pic.setStyleSheet(f'background:{bg};border-radius:12px;');pic.setPixmap(self.icon(ic,fg,25).pixmap(QSize(25,25)));r.addWidget(pic);col=QVBoxLayout();col.setSpacing(3);n=label(s['name'],'cardTitle');n.setToolTip(s['name']);col.addWidget(n);desc=label(s.get('description',''),'cardDetail',True);desc.setMaximumHeight(36);desc.setToolTip(s.get('description',''));col.addWidget(desc);r.addLayout(col,1)
        b=button('使用' if installed else '＋',lambda:self.owner.select_composer_skill(s) if installed else self.install(s),'primary' if installed else 'chip');b.setFixedWidth(54 if installed else 34);r.addWidget(b,0,Qt.AlignmentFlag.AlignTop);v.addLayout(r);v.addStretch(1)
        foot=QHBoxLayout();foot.addWidget(label(cat+' · '+('已安装' if installed else '公共文本技能')));foot.addStretch(1)
        if installed:foot.addWidget(button('移除',lambda:self.remove(s)))
        v.addLayout(foot);return card
    @staticmethod
    def clean(layout):
        while layout.count():
            i=layout.takeAt(0);w=i.widget()
            if w:w.hide();w.deleteLater()
    def column_count(self):return max(1,min(3,(self.scroll.viewport().width()+12)//285))
    def resizeEvent(self,event):
        super().resizeEvent(event)
        if hasattr(self,'cards') and self.column_count()!=self.columns:self.render()
    def render(self):
        if not hasattr(self,'cards'):return
        cols=self.column_count();self.columns=cols;self.clean(self.feature);self.clean(self.cards)
        ids={x['id'] for x in self.items};self.installed_button.setText(f'已安装 ({len(self.installed & ids)})');self.installed_button.setChecked(self.only_installed)
        for n,b in self.filters:b.setChecked(n==self.category)
        search=self.search.text().strip().casefold();featured=not self.only_installed and not search and self.category=='全部'
        self.feature_heading.setVisible(featured and bool(self.items));chosen=[x for x in self.items if x['id'] in ('literature_review','code_review','document_summary')][:3] or self.items[:3]
        if featured:
            for i,s in enumerate(chosen):self.feature.addWidget(self.make_card(s,True),i//cols,i%cols)
        vals=[s for s in self.items if (not self.only_installed or s['id'] in self.installed) and (self.category=='全部' or s.get('category','效率工具')==self.category) and all(t in (s['name']+' '+s.get('description','')+' '+s.get('category','')).casefold() for t in search.split())]
        if self.order=='名称':vals.sort(key=lambda x:x['name'])
        elif self.order=='已安装优先':vals.sort(key=lambda x:x['id'] not in self.installed)
        for i in range(3):self.feature.setColumnStretch(i,int(i<cols));self.cards.setColumnStretch(i,int(i<cols))
        for i,s in enumerate(vals):self.cards.addWidget(self.make_card(s),i//cols,i%cols)
        if not vals:self.cards.addWidget(label('暂无匹配技能，请刷新或切换筛选。'),0,0,1,cols)
