"""WorkBuddy-style group picker; UI-only authorization and result review."""
from pathlib import Path
import difflib
from PySide6.QtCore import Qt, QSize, QPoint
from PySide6.QtWidgets import (QFrame,QVBoxLayout,QHBoxLayout,QPushButton,QLineEdit,
    QListWidget,QListWidgetItem,QFileDialog,QInputDialog,QMessageBox,QDialog,
    QLabel,QPlainTextEdit,QTreeWidget,QTreeWidgetItem,QMenu,QComboBox,QTabWidget)
from .api import BrainError
from .workspace import (WorkspaceStore, safe_root, relative_selection, make_context, make_folder_context,
                        parse_edits, apply_edit, save_new, READ_SUFFIXES, MAX_FILES)

ROLE=Qt.ItemDataRole.UserRole
YES=QMessageBox.StandardButton.Yes


class GroupPopup(QFrame):
    def __init__(self, ui):
        super().__init__(ui.owner,Qt.WindowType.Popup|Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setObjectName('composerPopup'); self.ui=ui; self.setFixedWidth(282)
        layout=QVBoxLayout(self);layout.setContentsMargins(8,8,8,8);layout.setSpacing(4)
        self.search=QLineEdit();self.search.setObjectName('popupSearch');self.search.setMinimumHeight(34);self.search.setPlaceholderText('搜索分组');layout.addWidget(self.search)
        self.items=QListWidget();self.items.setObjectName('popupResults');self.items.setMinimumHeight(65);self.items.setMaximumHeight(245);layout.addWidget(self.items)
        self.items.itemClicked.connect(self.pick);self.items.itemActivated.connect(self.pick)
        self.search.textChanged.connect(self.refresh)
        sep=QFrame();sep.setFixedHeight(1);sep.setStyleSheet('background:#e6edf2;border:0;');layout.addWidget(sep)
        for title,icon,action in [('新建分组','new',lambda:ui.add_group(True)),('选择本地文件夹','folder',lambda:ui.add_group(False)),('取消分组','close',ui.remove_selection)]:
            b=QPushButton(title);b.setObjectName('popupFooter');b.setIcon(ui.icon(icon));b.setMinimumHeight(34);b.clicked.connect(lambda checked=False,f=action:self.action(f));layout.addWidget(b)
        self.refresh('')

    def refresh(self,text):
        self.items.clear()
        for g in self.ui.store.groups:
            if text.casefold() not in (g['name']+' '+g['root']).casefold():continue
            it=QListWidgetItem(self.ui.icon('folder'),g['name']+('  ✓' if self.ui.group and self.ui.group['id']==g['id'] else ''));it.setData(ROLE,g['id']);it.setToolTip(g['root']);it.setSizeHint(QSize(240,36));self.items.addItem(it)
        self.items.setFixedHeight(min(245,max(65,36*self.items.count()+4)))
        if not self.items.count():
            it=QListWidgetItem('暂无匹配分组');it.setFlags(Qt.ItemFlag.NoItemFlags);self.items.addItem(it)
        self.adjustSize()

    def show_near(self):
        anchor=self.ui.group_button;self.adjustSize();pos=anchor.mapToGlobal(QPoint(0,0));screen=anchor.screen().availableGeometry()
        x=max(screen.left(),min(pos.x(),screen.right()-self.width()+1));y=pos.y()-self.height()-5
        if y<screen.top():y=pos.y()+anchor.height()+5
        self.move(x,max(screen.top(),min(y,screen.bottom()-self.height()+1)));self.show();self.search.setFocus()

    def pick(self,item):
        gid=item.data(ROLE)
        if gid:self.action(lambda:self.ui.select(gid))

    def action(self,fn):
        self.close();fn()


class WorkspaceUI:
    def __init__(self,owner,icon):
        self.owner=owner;self.icon=icon;self.store=None;self.group=None;self.files=[];self.edit=False;self.output_only=False
        self.stream_context=None;self.pending_job=None;self.jobs={};self.results={};self.chat_result=None;self.current_task=None
        self.popup=None

    def warn(self,message):QMessageBox.warning(self.owner,'本地工作区',str(message))

    def sidebar(self,layout):
        self.tree=QTreeWidget();self.tree.setHeaderHidden(True);self.tree.setObjectName('workspaceTree');self.tree.setMaximumHeight(155);self.tree.setMinimumHeight(44);self.tree.setIndentation(15);self.tree.setRootIsDecorated(True)
        self.tree.itemClicked.connect(self.tree_pick);self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu);self.tree.customContextMenuRequested.connect(self.tree_menu);layout.addWidget(self.tree)

    def footer(self,layout):
        self.group_button=QPushButton('选择分组  ⌄');self.group_button.setObjectName('flat');self.group_button.setIcon(self.icon('folder'));self.group_button.clicked.connect(self.open_popup);layout.addWidget(self.group_button)
        self.files_button=QPushButton('文件 0');self.files_button.setObjectName('flat');self.files_button.setIcon(self.icon('paperclip'));self.files_button.clicked.connect(self.file_scope_menu);layout.addWidget(self.files_button);self.files_button.hide()
        self.permission=QPushButton('默认权限');self.permission.setObjectName('flat');self.permission.setIcon(self.icon('shield'));self.permission.clicked.connect(self.permission_menu);layout.addWidget(self.permission)

    def chat_actions(self,layout):
        self.chat_button=QPushButton('查看修改 / 保存到分组');self.chat_button.setIcon(self.icon('folder'));self.chat_button.clicked.connect(lambda:self.review(self.chat_result));layout.addWidget(self.chat_button,alignment=Qt.AlignmentFlag.AlignRight);self.chat_button.hide()

    def task_actions(self,layout):
        self.task_button=QPushButton('查看修改 / 保存到分组');self.task_button.setIcon(self.icon('folder'));self.task_button.clicked.connect(lambda:self.review(self.results.get(self.current_task)));layout.addWidget(self.task_button);self.task_button.hide()

    def login(self,identity):
        self.reset()
        api=self.owner.client.api
        if getattr(api,'is_demo',False):return
        try:
            origin=str(api.http.base_url)
            self.store=WorkspaceStore(identity['account_id'],origin)
            self.refresh_tree()
        except (BrainError,OSError,KeyError) as exc:self.warn(exc)

    def reset(self):
        if self.popup is not None:self.popup.close();self.popup=None
        self.store=None;self.stream_context=None;self.pending_job=None;self.jobs.clear();self.results.clear();self.current_task=None
        self.clear_selection();self.tree.clear();self.task_button.hide()

    def clear_selection(self):
        self.group=None;self.files=[];self.edit=False;self.output_only=False;self.chat_result=None;self.chat_button.hide();self.update()

    def remove_selection(self):
        if self.group and self.owner.session_id is not None and self.owner._messages:
            if QMessageBox.question(self.owner,'取消分组','已上传的文件文本仍在原云端会话中。开启新任务以避免继续使用旧文档上下文？',QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.No,QMessageBox.StandardButton.No)!=YES:return
            draft=self.owner.input.toPlainText();self.owner.start_draft();self.owner.input.setPlainText(draft)
        else:self.clear_selection()

    def state(self):return self.group,list(self.files),self.edit,self.output_only
    def restore_state(self,state):
        self.group,self.files,self.edit,self.output_only=state;self.update()

    def update(self):
        g=self.group
        self.group_button.setText((g['name'][:15]+('…' if len(g['name'])>15 else '')+'  ⌄') if g else '选择分组  ⌄');self.group_button.setToolTip(g['root'] if g else '选择本地工作区')
        self.files_button.setVisible(bool(g));self.files_button.setText('仅新建' if self.output_only else '文件 '+str(len(self.files)) if self.files else '文件夹 · 自主');self.files_button.setToolTip('\n'.join(self.files) if self.files else '智能体按需遍历和读取分组；点击可手动限定文件。')
        self.permission.setText('预览修改  ⌄' if g and self.edit else '仅分析  ⌄' if g else '默认权限')

    def open_popup(self):
        if self.owner.busy or not self.owner.logged_in:return
        if not self.store:self.warn('请连接正式 Brain 并完成账号登录后使用分组。');return
        if self.popup is not None:
            self.popup.close();self.popup=None;return
        popup=GroupPopup(self);self.popup=popup;popup.destroyed.connect(lambda *_:self.popup_closed(popup));popup.show_near()

    def popup_closed(self,popup):
        if self.popup is popup:self.popup=None

    def add_group(self,custom):
        if not self.store:return
        path=QFileDialog.getExistingDirectory(self.owner,'选择分组的本地文件夹',self.group['root'] if self.group else str(Path.home()))
        if not path:return
        name=None
        if custom:
            name,ok=QInputDialog.getText(self.owner,'新建分组','分组名称：',text=Path(path).name)
            if not ok:return
        try:
            g=self.store.add(path,name);self.refresh_tree();self.select(g['id'])
        except (BrainError,OSError) as exc:self.warn(exc)

    def select(self,gid):
        if self.owner.busy or not self.store:return
        group=self.store.get(gid)
        if not group:return
        try:safe_root(group['root'])
        except BrainError as exc:self.warn(exc);return
        if not self.group or self.group['id']!=gid:
            if self.owner.session_id is not None and self.owner._messages:
                if QMessageBox.question(self.owner,'切换工作区','为避免不同分组的文档上下文混用，将开启新任务并保留未发送的输入。继续？',QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.No,QMessageBox.StandardButton.No)!=YES:return
                draft=self.owner.input.toPlainText();self.owner.start_draft();self.owner.input.setPlainText(draft)
            self.group=group;self.files=[];self.edit=False;self.output_only=False
        self.chat_result=None;self.chat_button.hide();self.update();self.owner.return_chat()

    def refresh_tree(self):
        self.tree.clear()
        if not self.store:return
        for g in self.store.groups:
            it=QTreeWidgetItem([g['name']]);it.setIcon(0,self.icon('folder'));it.setToolTip(0,g['root']);it.setData(0,ROLE,{'kind':'group','id':g['id']});self.tree.addTopLevelItem(it)
            for h in [r for r in self.store.history if r.get('group_id')==g['id']][:8]:
                child=QTreeWidgetItem([h['title']]);child.setData(0,ROLE,h);child.setToolTip(0,h['title']);it.addChild(child)
            it.setExpanded(True)

    def tree_pick(self,item,column):
        if self.owner.busy:return
        row=item.data(0,ROLE)
        if not isinstance(row,dict):return
        if row.get('kind')=='group':self.select(row['id'])
        elif row.get('kind') in ('session','task'):self.owner.open_history(row['kind'],row['id'])

    def tree_menu(self,pos):
        if self.owner.busy or not self.store:return
        it=self.tree.itemAt(pos);row=it.data(0,ROLE) if it else None
        if not row:return
        if row.get('kind') in ('session','task'):
            self.owner.history_menu(row,self.tree.viewport().mapToGlobal(pos));return
        if row.get('kind')!='group':return
        menu=QMenu(self.tree);act=menu.addAction('移除分组（不删除本地文件）')
        if menu.exec(self.tree.viewport().mapToGlobal(pos))==act:
            if QMessageBox.question(self.owner,'移除分组','仅移除本机分组记录，不删除本地文件和云端任务。继续？')!=YES:return
            try:
                self.store.remove(row['id'])
                if self.group and self.group['id']==row['id']:self.clear_selection()
                self.refresh_tree()
            except OSError as exc:self.warn(exc)

    def choose_files(self):
        if not self.group:return False
        pattern=' '.join('*'+s for s in sorted(READ_SUFFIXES))
        paths,_=QFileDialog.getOpenFileNames(self.owner,'选择本次需要分析的文件（仅工作区内）',self.group['root'],'支持的文档 ('+pattern+')')
        if not paths:return False
        try:
            if len(paths)>MAX_FILES:raise BrainError('每次最多选择 8 个文件。')
            self.files=[relative_selection(self.group['root'],p) for p in paths];self.output_only=False;self.update();return True
        except (BrainError,OSError) as exc:self.warn(exc);return False

    def file_scope_menu(self):
        if not self.group or self.owner.busy:return
        menu=QMenu(self.owner)
        auto=menu.addAction('自主分析当前文件夹（包含子目录）')
        manual=menu.addAction('手动选择具体文件')
        output=menu.addAction('仅生成新文档（不读取文件）')
        for action,checked in ((auto,not self.files and not self.output_only),(manual,bool(self.files)),(output,self.output_only)):
            action.setCheckable(True);action.setChecked(checked)
        selected=menu.exec(self.files_button.mapToGlobal(QPoint(0,self.files_button.height())))
        if selected==manual:self.choose_files()
        elif selected==auto:self.files=[];self.output_only=False
        elif selected==output:self.files=[];self.output_only=True;self.edit=False
        self.update()

    def permission_menu(self):
        if not self.group:
            QMessageBox.information(self.owner,'工作区权限','先选择分组。每次任务确认访问范围后，智能体才可按需读取并发送相关内容。实际写入仍需逐文件确认。');return
        menu=QMenu(self.owner);read=menu.addAction('仅分析（默认）');edit=menu.addAction('允许修改（暂存、逐文件审核）')
        for a,b in ((read,not self.edit),(edit,self.edit)):a.setCheckable(True);a.setChecked(b)
        action=menu.exec(self.permission.mapToGlobal(QPoint(0,self.permission.height())))
        if action==read:self.edit=False
        elif action==edit:self.edit=True;self.output_only=False
        self.update()

    def authorize(self,ctx,payload):
        # Local-only preview. No network request before acceptance. Show exact
        # transmitted text, including excerpts, so the user can cancel sensitive data.
        dialog=QDialog(self.owner);dialog.setWindowTitle('本次工作区分析授权')
        geo=self.owner.screen().availableGeometry();dialog.resize(min(860,max(400,geo.width()-100)),min(640,max(300,geo.height()-100)))
        layout=QVBoxLayout(dialog)
        heading=QLabel('分组：'+ctx.title);heading.setTextFormat(Qt.TextFormat.PlainText);heading.setObjectName('cardTitle');layout.addWidget(heading)
        info=QLabel('确认后，将下列文件名和提取文本发送至 SCNet Brain / Qwen，可能保存至云端任务或会话。请先检查是否含有敏感资料。'+(' 写入前仍须逐文件确认。' if ctx.edit else ' 本次不覆盖原文件。'));info.setWordWrap(True);layout.addWidget(info)
        cov=ctx.coverage
        if cov is not None:
            summary=f"发现 {cov['eligible']} 个候选文件 · 完整文本 {cov['complete_files']} · 摘录 {cov['excerpt_files']} · 未纳入 {cov['not_included']}"
            if cov['scan_limited']:summary+=' · 扫描达到目录上限'
            if cov['skipped_entries']:summary+=' · 已跳过排除项/不支持项'
            if cov['excerpt_files'] or cov['not_included'] or cov['scan_limited'] or cov['skipped_entries'].get('unavailable'):
                summary+='\n本次并非完整项目审查。可返回后手动选择其他文件分批分析。'
        else:summary=f'已选择 {len(ctx.files)} 个文件' if ctx.files else '仅提交任务文本，用于生成新文档（未读取文件）。'
        label=QLabel(summary);label.setWordWrap(True);layout.addWidget(label)
        tabs=QTabWidget();names=QPlainTextEdit();names.setReadOnly(True)
        lines=[('完整提取  ' if f.complete else '开头摘录  ')+f.path for f in ctx.files]
        if cov and cov['not_included_path_sample']:
            lines+=['','未纳入文件示例：']+cov['not_included_path_sample']
        names.setPlainText('\n'.join(lines) or '无文件（已明确选择仅生成新文档）');tabs.addTab(names,'本次读取范围')
        raw=QPlainTextEdit();raw.setReadOnly(True);raw.setPlainText(payload);tabs.addTab(raw,'预览实际发送内容');layout.addWidget(tabs,1)
        row=QHBoxLayout();row.addStretch(1);cancel=QPushButton('返回');send=QPushButton('确认发送');send.setObjectName('primary');cancel.setDefault(True);send.setAutoDefault(False);row.addWidget(cancel);row.addWidget(send);layout.addLayout(row)
        cancel.clicked.connect(dialog.reject);send.clicked.connect(dialog.accept)
        return dialog.exec()==QDialog.DialogCode.Accepted

    def prepare(self,text):
        """Default to real folder contents; never silently submit an empty scan."""
        if not self.group:return text,None
        try:
            if self.output_only:
                ctx,payload=make_context(self.group,[],text,False)
            elif self.files:
                ctx,payload=make_context(self.group,self.files,text,self.edit)
            else:
                ctx,payload=make_folder_context(self.group,text,self.edit)
            if not self.authorize(ctx,payload):return None
            return payload,ctx
        except (BrainError,OSError) as exc:self.warn(exc);return None

    def bind(self,ctx,kind,rid):
        if not ctx or not self.store:return
        try:self.store.bind(ctx.group_id,kind,rid,ctx.instruction);self.refresh_tree()
        except (BrainError,OSError) as exc:self.owner.statusBar().showMessage('任务仍有效，但本地分组关联保存失败：'+str(exc))

    def restore_history(self,sid):
        self.clear_selection()
        if self.store:
            g=self.store.group_for('session',sid)
            if g:self.group=g;self.update()

    def begin_stream(self,ctx,sid):
        self.stream_context=ctx;self.chat_result=None;self.chat_button.hide();self.bind(ctx,'session',sid)

    def end_stream(self,result):
        ctx=self.stream_context;self.stream_context=None
        if ctx and result.get('complete') and result.get('answer'):
            self.chat_result=(ctx,result['answer']);self.chat_button.show()

    def begin_job(self,ctx):self.pending_job=ctx;self.task_button.hide()
    def job_created(self,tid):
        ctx=self.pending_job;self.pending_job=None
        if ctx:self.jobs[tid]=ctx;self.bind(ctx,'task',tid)
        self.current_task=tid;self.task_button.hide()

    def task_update(self,task,visible=True):
        tid=task['task_id']
        if visible:self.current_task=tid
        if task['status']=='succeeded' and task.get('result') and tid in self.jobs:
            self.results[tid]=(self.jobs.pop(tid),str(task['result']))
            while len(self.results)>12:self.results.pop(next(iter(self.results)))
        elif task['status'] in ('failed','cancelled','interrupted'):self.jobs.pop(tid,None)
        if visible:self.task_button.setVisible(tid in self.results and task['status']=='succeeded')

    def failed(self,name):
        if name=='stream':self.stream_context=None;self.chat_result=None;self.chat_button.hide()
        if name=='task_submit':self.pending_job=None;self.task_button.hide()

    def review(self,record):
        if self.owner.busy or not self.owner.logged_in or not record or not self.store:return
        ctx,answer=record
        group=self.store.get(ctx.group_id)
        if not group or Path(group['root'])!=ctx.root:self.warn('分组已移除或文件夹已变更，不能应用之前的修改。');return
        try:edits=parse_edits(ctx,answer)
        except BrainError as exc:self.warn(exc);edits=[]
        dialog=QDialog(self.owner);dialog.setWindowTitle('工作区 · 审核结果');dialog.resize(870,650);layout=QVBoxLayout(dialog)
        title=QLabel('分组：'+ctx.title+'  ·  '+('逐文件审核修改' if edits else '保存新文档'));title.setTextFormat(Qt.TextFormat.PlainText);layout.addWidget(title)
        description=QLabel('最终结果可编辑后另存。已有文件修改先备份并校验原始内容；Office/PDF 原文件不覆盖。');description.setWordWrap(True);layout.addWidget(description)
        selector=QComboBox();selector.addItem('最终结果（可另存为新文件）',None)
        for i,e in enumerate(edits):selector.addItem('修改建议 · '+e.file.path,i)
        layout.addWidget(selector)
        preview=QPlainTextEdit();preview.setReadOnly(True);layout.addWidget(preview,1)
        buttons=QHBoxLayout();save=QPushButton('另存为新文件');save.setObjectName('primary');apply=QPushButton('确认应用此文件');close=QPushButton('关闭');buttons.addWidget(save);buttons.addWidget(apply);buttons.addStretch(1);buttons.addWidget(close);layout.addLayout(buttons)
        # Show the raw result as text, not an executable document or HTML.
        def refresh(*_):
            index=selector.currentData();apply.setEnabled(index is not None);save.setEnabled(index is None)
            preview.setReadOnly(index is not None)
            if index is None:preview.setPlainText(answer)
            else:
                e=edits[index];diff=''.join(difflib.unified_diff(e.file.text.splitlines(True),e.content.splitlines(True),fromfile='原文件',tofile='建议内容'))
                preview.setPlainText(diff+'\n\n========== 完整建议内容 ==========\n'+e.content)
        def write():
            index=selector.currentData()
            if index is None:return
            e=edits[index]
            if QMessageBox.question(dialog,'最终写入确认','将以下文件替换为预览中的完整内容？\n'+str(ctx.root/e.file.path)+'\n原始文件将备份。',QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.No,QMessageBox.StandardButton.No)!=YES:return
            try:
                backup=apply_edit(ctx,e,self.store.directory/'backups');QMessageBox.information(dialog,'保存成功','已更新：'+e.file.path+'\n备份：'+str(backup));apply.setEnabled(False)
            except (BrainError,OSError,UnicodeError) as exc:self.warn(exc)
        def save_result():
            path,_=QFileDialog.getSaveFileName(dialog,'另存为工作区新文档',str(ctx.root/'Tongyu_result.md'),'Markdown (*.md);;文本 (*.txt);;Word (*.docx)')
            if not path:return
            if QMessageBox.question(dialog,'确认新建文件','保存以下新文件（不覆盖已有文件）？\n'+path,QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.No,QMessageBox.StandardButton.No)!=YES:return
            try:p=save_new(ctx,path,preview.toPlainText());QMessageBox.information(dialog,'已保存',str(p))
            except (BrainError,OSError,UnicodeError) as exc:self.warn(exc)
        selector.currentIndexChanged.connect(refresh);save.clicked.connect(save_result);apply.clicked.connect(write);close.clicked.connect(dialog.accept);refresh();dialog.exec()
