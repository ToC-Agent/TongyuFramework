"""Qt glue for the project tool loop. Network and tool work stays on the existing
serial worker; GUI actions only authorize, select and review. No remote writes.
"""
import difflib
from pathlib import Path
from PySide6.QtCore import Qt,QTimer
from PySide6.QtWidgets import (QDialog,QVBoxLayout,QHBoxLayout,QLabel,QPlainTextEdit,
    QListWidget,QPushButton,QMessageBox,QComboBox,QScrollArea,QWidget,QGridLayout,QFrame,QInputDialog)
from .api import BrainError
from .project_client import ClientRun
from .project_tools import ProjectTools
from .feishu_cli import Feishu
from .feishu_capabilities import OPERATIONS,WRITE_TOOLS
from .feishu_approval import ApprovalGate
from .connector_ui import AuthStatus
from .auth_session import auth_log
from .feishu_setup import AUTH_OPTIONS,SCOPES
from .workspace import RunContext,safe_root
from .workflow import ACTIVE,Workflow

YES=QMessageBox.StandardButton.Yes
NO=QMessageBox.StandardButton.No




class ProjectUI:
    def __init__(self,owner):
        self.owner=owner;self.run=None;self.completed={};self.feishu=None
        self.pending_identity=None;self.label=None;self.review_button=None;self.connector_button=None
        self.chip_box=None;self.chip_label=None;self.progress={}
        self.bound_feishu=None;self.auth_status=None;self.auth_for_task=False;self.connection_state="idle"
        self.gate=None;self.approval_dialog=None;self.approval_request=None
        self.approval_timer=QTimer(owner);self.approval_timer.setInterval(180);self.approval_timer.timeout.connect(self.poll_approval);self.approval_timer.start()
    def footer(self,layout):
        # The selected connector is displayed with the other composer chips.
        # Keep the footer signature for compatibility with the workspace layout.
        pass

    def composer_chip(self,layout):
        self.chip_box,self.chip_label,_=self.owner.make_context_chip(self.clear_connector,'移除本次飞书连接器')
        layout.addWidget(self.chip_box);self.chip_box.hide()

    def update_attachment(self):
        if self.chip_box is not None:
            self.chip_box.setVisible(bool(self.feishu))
            if self.feishu:
                self.chip_label.setText('飞书 · '+self.feishu['name'][:12])
                self.chip_label.setToolTip('已添加飞书，发送时授权当前任务')
        self.owner.update_expert_chip()

    def actions(self,layout):
        self.label=QLabel('');self.label.setWordWrap(True);self.label.hide();layout.addWidget(self.label)
        self.review_button=QPushButton('审核并应用工作区修改');self.review_button.setObjectName('primary');self.review_button.clicked.connect(self.review);self.review_button.hide();layout.addWidget(self.review_button)
    def reset(self):
        self.close_gate()
        self.run=None;self.completed.clear();self.progress.clear();self.feishu=None;self.pending_identity=None
        self.bound_feishu=None;self.connection_state="idle";self.auth_for_task=False
        if self.auth_status:self.auth_status.request_cancel()
        if self.label:self.label.hide()
        if self.review_button:self.review_button.hide()
        self.update_attachment();self.update_connector_card()
    def update_connector_card(self):
        cards=getattr(self.owner,'connector_list',None)
        if cards is not None:cards.set_feishu_state(self.connection_state,self.bound_feishu)

    def can_leave(self):
        w=self.owner
        if w.busy or w.poll_inflight:
            w.statusBar().showMessage('本地工具请求尚未结束，请在请求返回后操作。');return False
        if self.active():
            if QMessageBox.question(w,'停止本地工具连接','云端任务可能直到工具等待超时才结束。未确认的修改不会写入，暂存会丢失。仍要离开？',YES|NO,NO)!=YES:return False
        if w.poll_inflight or w.busy:
            w.statusBar().showMessage('请求正在处理，请在返回结果后退出。');return False
        return True
    def clear_connector(self):
        # Removing a composer chip does not revoke OAuth or stop a running job.
        self.feishu=None
        self.update_attachment();self.update_connector_card()

    def disconnect_feishu(self):
        w=self.owner
        if w.busy or w.poll_inflight or self.active():
            w.statusBar().showMessage('请先完成当前工具任务，再断开飞书。');return
        self.bound_feishu=None;self.connection_state='idle';self.clear_connector()
        w.statusBar().showMessage('已断开 Tongyu 飞书连接。CLI 授权保留在本机，未撤销飞书应用权限。')
    def attach_feishu(self):
        w=self.owner
        if not self.bound_feishu or not w.logged_in:
            w.statusBar().showMessage('请先完成飞书授权。');return
        if not w.prepare_composer_job():
            w.statusBar().showMessage('未添加飞书：已取消开启独立任务。');return
        self.feishu=dict(self.bound_feishu)
        self.update_attachment();w.return_chat();w.input.setFocus()
        w.statusBar().showMessage('飞书已添加至当前任务，发送时确认数据授权。')

    def connect_feishu(self,use_in_task=True,expand=False,force=False):
        w=self.owner
        if not w.logged_in:return
        if w.busy or self.auth_status:
            w.statusBar().showMessage('已有请求正在处理，请稍后再选择飞书。');return
        if self.bound_feishu and not (expand or force):
            if use_in_task:self.attach_feishu()
            return
        if self.active() or w.poll_inflight:
            w.statusBar().showMessage('当前工具任务正在执行，完成后可连接或扩展授权。');return
        if w._composer_connectors.get('feishu.cli',{}).get('status') not in ('available','approval_required'):
            w.statusBar().showMessage('服务端尚未提供飞书工具，请刷新能力列表。');return
        if not w.workspace.store:
            QMessageBox.warning(w,'飞书','无法确认当前账号的本地配置目录。请重新登录。');return
        option=None
        if expand:
            labels=[v[0] for v in AUTH_OPTIONS.values()]
            selected,ok=QInputDialog.getItem(w,'扩展飞书授权','选择本次需要的业务权限（一次申请一类）：',labels,1,False)
            if not ok:return
            option=next(k for k,v in AUTH_OPTIONS.items() if v[0]==selected)
        expected_id=(self.bound_feishu or {}).get('id')
        prompt=('为「'+AUTH_OPTIONS[option][0]+'」发起增量 OAuth。请在飞书网页核对权限；可能包括该业务域的读写权限。企业审批不能绕过。\n\n连接不会执行任何业务写入。已有本地配置不删除。继续？' if expand else 'Tongyu 自动准备官方原生 CLI，并验证当前飞书个人 OAuth 身份。未授权时打开官方网页。默认仅申请云文档搜索、读取、日程权限。继续？')
        if QMessageBox.question(w,'扩展飞书授权' if expand else '连接飞书',prompt,YES|NO,NO)!=YES:return
        config_dir=w.workspace.store.directory/'feishu-cli'
        self.auth_for_task=bool(use_in_task);self.connection_state='connecting';self.update_connector_card()
        try:
            status=AuthStatus(w);self.auth_status=status
            session=status.session  # only pure-Python state is passed to worker
            kwargs={}
            if expand:kwargs.update(expand=True,option=option)
            if expected_id:kwargs['expected_id']=expected_id
            w.submit('feishu_check',lambda:session.run(config_dir,**kwargs),'正在连接飞书…')
        except Exception as exc:
            auth_log('ui_start_failed '+type(exc).__name__)
            self.finish_auth();self.connection_state='error';self.update_connector_card()
            w.set_busy(False,'飞书连接未启动，可重试。')
            QMessageBox.warning(w,'飞书','无法启动授权流程，请查看本地诊断日志。')
    def finish_auth(self):
        status=self.auth_status;self.auth_status=None
        cancelled=bool(status and status.session.cancel.is_set())
        if status:status.finish()
        return cancelled
    def connected(self,identity):
        w=self.owner;cancelled=self.finish_auth()
        if cancelled or not w.logged_in:
            self.bound_feishu=None;self.clear_connector();self.connection_state='idle';self.update_connector_card();return
        same=bool(self.bound_feishu and self.bound_feishu['id']==identity['id'])
        if not same and QMessageBox.question(w,'确认飞书身份','绑定当前 Tongyu 账号到以下飞书用户：\n'+identity['name']+'\n\n每次任务单独授权；新增能力受飞书 OAuth 和企业权限限制；写入必须逐次确认。',YES|NO,NO)!=YES:
            self.bound_feishu=None;self.clear_connector();self.connection_state='idle';self.update_connector_card();return
        self.bound_feishu=dict(identity);self.connection_state='connected'
        if self.feishu:self.feishu=dict(identity)
        self.update_connector_card()
        w.statusBar().showMessage('飞书 CLI 已核验。按实际授权使用。')
        if identity.get('authorization_notice'):
            QMessageBox.information(w,'飞书授权核验结果',identity['authorization_notice'])
        attach=self.auth_for_task;self.auth_for_task=False
        if attach:self.attach_feishu()
    def auth_failed(self):
        cancelled=self.finish_auth();self.auth_for_task=False;self.bound_feishu=None;self.clear_connector();self.connection_state='idle' if cancelled else 'error';self.update_connector_card()
        return cancelled
    def close_gate(self):
        if self.gate:self.gate.close();self.gate=None
        if self.approval_request:self.approval_request.resolve(False)
        if self.approval_dialog:self.approval_dialog.reject()
    def poll_approval(self):
        if self.approval_dialog is not None:
            if self.approval_request.done.is_set():self.approval_dialog.reject()
            return
        if not self.gate:return
        req=self.gate.take()
        if req is None:return
        w=self.owner
        if not w.logged_in or not self.active():req.resolve(False);return
        d=QDialog(w);d.setWindowTitle('飞书操作确认 · '+req.title);d.setModal(False);d.resize(620,460)
        layout=QVBoxLayout(d);label=QLabel('请核对目标与完整参数。仅批准这一次操作；45 秒内未确认即拒绝。已提交的飞书操作无法由 Tongyu 自动撤回。');label.setWordWrap(True);layout.addWidget(label)
        text=QPlainTextEdit();text.setReadOnly(True);text.setPlainText(req.detail);layout.addWidget(text,1)
        r=QHBoxLayout();r.addStretch();deny=QPushButton('拒绝');yes=QPushButton('确认执行这一次');yes.setObjectName('primary');r.addWidget(deny);r.addWidget(yes);layout.addLayout(r)
        self.approval_dialog=d;self.approval_request=req
        deny.clicked.connect(d.reject);yes.clicked.connect(d.accept)
        def finished(code):
            req.resolve(code==QDialog.DialogCode.Accepted.value and w.logged_in and self.active())
            self.approval_dialog=None;self.approval_request=None;d.deleteLater()
        d.finished.connect(finished);d.show();d.raise_();d.activateWindow()

    def open_details(self):
        w=self.owner;d=QDialog(w);d.setWindowTitle('飞书 CLI · 能力与授权');g=w.screen().availableGeometry();d.resize(min(1040,g.width()-80),min(740,g.height()-80));layout=QVBoxLayout(d)
        title=QLabel('飞书 CLI');title.setObjectName('sectionTitle');layout.addWidget(title)
        status=QLabel(('已连接 · '+str(self.bound_feishu.get('name',''))+' · 当前授权 '+str(len(self.bound_feishu.get('scopes',[])))+' 项 scope') if self.bound_feishu else '未连接 · 请先连接官方 CLI');status.setTextFormat(Qt.TextFormat.PlainText);layout.addWidget(status)
        note=QLabel('能力列表为 Tongyu 已接入的操作，不代表全部权限已获批。扩展授权按业务域申请；写入仍需逐次确认。文件传输还需绑定工作区。');note.setWordWrap(True);layout.addWidget(note)
        if self.bound_feishu:
            scopes=QPlainTextEdit();scopes.setReadOnly(True);scopes.setMaximumHeight(88);scopes.setPlainText('实际核验权限：\n'+'\n'.join(self.bound_feishu.get('scopes',[])));layout.addWidget(scopes)
        sc=QScrollArea();sc.setWidgetResizable(True);content=QWidget();grid=QGridLayout(content);grid.setAlignment(Qt.AlignmentFlag.AlignTop);grid.setSpacing(12);sc.setWidget(content);layout.addWidget(sc,1)
        entries=[('云文档搜索','drive +search',False),('读取云文档','docs +fetch',False),('查询日程','calendar +agenda',False)]+[(v[0],' '.join(v[1]),v[-1]) for v in OPERATIONS.values()]
        for i,(name,cmd,write) in enumerate(entries):
            card=QFrame();card.setObjectName('marketCard');card.setFixedHeight(84);v=QVBoxLayout(card);v.setContentsMargins(12,8,12,8);a=QLabel(name);a.setObjectName('cardTitle');v.addWidget(a);b=QLabel(cmd+' · '+('逐次确认' if write else '按授权读取'));b.setObjectName('muted');b.setWordWrap(True);v.addWidget(b);grid.addWidget(card,i//3,i%3)
        r=QHBoxLayout();r.addStretch();
        for label,fn in [('核验连接',lambda:self.connect_feishu(False,force=True)),('扩展授权',lambda:self.connect_feishu(False,expand=True)),('添加至任务',lambda:self.connect_feishu(True))]:
            b=QPushButton(label);b.clicked.connect(lambda checked=False,f=fn:(d.accept(),f()));r.addWidget(b)
        layout.addLayout(r);d.exec()

    def desired(self):
        ws=self.owner.workspace
        return bool((ws.group and not ws.output_only) or self.feishu)
    def start(self,text,options,name):
        w=self.owner;ws=w.workspace
        if not self.desired():return False
        if w.task_active or w.poll_inflight or (self.run is not None and self.run.tid):QMessageBox.information(w,'工作区','请先完成或取消现有协作任务。');return True
        group=ws.group if ws.group and not ws.output_only else None
        files=list(ws.files) if group else [];edit=bool(group and ws.edit)
        details=[]
        if group:details.append('目录：'+group['root']+'\n范围：'+ ('仅选定 '+str(len(files))+' 个文件' if files else '允许按需遍历该目录及子目录（跳过排除项）')+'\n权限：'+('多轮暂存修改；最终逐文件审核写入' if edit else '仅分析'))
        if self.feishu:details.append('飞书：'+self.feishu['name']+' · 已授权的协同数据读取')
        details.append('这是独立协作任务，不会自动继承普通对话历史。\n模型按需读取，文件名、片段和飞书返回内容会传给 SCNet Brain/Qwen，可能进入任务上下文及最终结果。请勿授权含密钥或无关敏感资料的目录/资源。\n最多 80 次工具调用，不能执行 shell，不会自动修改磁盘。')
        if QMessageBox.question(w,'授权智能体工具', '\n\n'.join(details),YES|NO,NO)!=YES:return True
        self.close_gate()
        if self.feishu and QMessageBox.question(w,'飞书写入权限','是否允许本任务提出飞书写入请求（创建、修改、发送消息、文件传输等）？每次真实写入前仍要单独确认。选否则只读。',YES|NO,NO)==YES:self.gate=ApprovalGate()
        try:
            tools=ProjectTools(group,files,edit,Feishu(self.feishu,self.gate) if self.feishu else None)
        except (BrainError,OSError) as exc:self.close_gate();QMessageBox.warning(w,'工作区',str(exc));return True
        self.run=ClientRun(w.client.api,tools)
        # Bind group history, but never use the old snapshot proposal parser for
        # tool-based runs. Stage review is independently bound to this run.
        ctx=RunContext(group['id'],safe_root(group['root']),group['name'],(),False,text) if group else None
        ws.begin_job(ctx);w._pending_profile_name=name;w._pending_task_title=text;w._pending_task_source='feishu' if self.feishu else 'workspace';w.task_subject.setText(name+' · '+text[:90]);w.task_input.setPlainText(text)
        run=self.run
        w.submit('task_submit',lambda:run.start(text,options),'正在创建带工具的云端任务…')
        w.input.clear();w.clear_composer_options()
        return True
    def tick(self,tid):
        if self.run and self.run.tid==tid:return self.run.tick()
        return Workflow(self.owner.client.api).inspect(tid)
    def active(self):return self.run is not None and self.run.tid is not None
    def task_update(self,task,visible=True):
        tid=task['task_id'];run=self.run
        if run and run.tid==tid:
            self.progress[tid]=f'Agent Harness · 本地调用 {run.tools.calls} 次 · 已读取 {len(run.tools.successful_reads)} 个文件 · 暂存 {len(run.tools.stages)} 个修改 · 最近：{run.tools.last or "等待规划"}'
            if task['status'] not in ACTIVE:
                if task['status']=='succeeded' and run.tools.stages:
                    self.completed[tid]=run.tools
                    while len(self.completed)>8:self.completed.pop(next(iter(self.completed)))
                self.close_gate();self.run=None
        if visible:
            self.label.setText(self.progress.get(tid,''));self.label.setVisible(tid in self.progress)
            self.review_button.setVisible(bool(tid in self.completed and self.completed[tid].stages and task['status']=='succeeded'))
        while len(self.progress)>40:self.progress.pop(next(iter(self.progress)))

    def failed(self,name):
        if name=='task_submit':self.close_gate();self.run=None
    def review(self):
        w=self.owner;tools=self.completed.get(w.task_id)
        if w.busy or w.poll_inflight or not w.logged_in or not tools or not tools.stages:return
        group=w.workspace.store.get(tools.group['id']) if w.workspace.store else None
        try:
            if not group or safe_root(group['root'])!=tools.root:raise BrainError('工作区已变化，不能应用。')
        except (BrainError,OSError) as exc:QMessageBox.warning(w,'审核',str(exc));return
        d=QDialog(w);d.setWindowTitle('工作区 · 多轮修改审核');geo=w.screen().availableGeometry();d.resize(min(900,geo.width()-80),min(650,geo.height()-80));layout=QVBoxLayout(d)
        title=QLabel('修改已暂存在本地内存，尚未写入。逐文件检查差异并确认；关闭客户端会丢失未应用的暂存。');title.setWordWrap(True);layout.addWidget(title)
        combo=QComboBox();layout.addWidget(combo);preview=QPlainTextEdit();preview.setReadOnly(True);layout.addWidget(preview,1)
        row=QHBoxLayout();apply=QPushButton('确认应用此文件');apply.setObjectName('primary');close=QPushButton('关闭');row.addWidget(apply);row.addStretch();row.addWidget(close);layout.addLayout(row)
        def refresh(*_):
            stage=tools.stages.get(combo.currentData());apply.setEnabled(stage is not None)
            if not stage:preview.clear();return
            old=stage.original.text if stage.original else ''
            preview.setPlainText(''.join(difflib.unified_diff(old.splitlines(True),stage.text.splitlines(True),fromfile='原文件',tofile=stage.path))+'\n\n===== 完整新内容 =====\n'+stage.text)
        def repopulate():
            combo.clear()
            for rel,stage in tools.stages.items():combo.addItem(('修改 · ' if stage.original else '新建 · ')+rel,rel)
            refresh()
        def commit():
            rel=combo.currentData()
            if not rel or QMessageBox.question(d,'确认写入',str(tools.root/rel)+'\n确认写入预览内容？已有文件将备份并检查原始哈希。',YES|NO,NO)!=YES:return
            try:
                backup=tools.apply(rel,w.workspace.store.directory/'backups');QMessageBox.information(d,'已写入',rel+ ('\n备份：'+str(backup) if backup else '\n新文件已创建'));repopulate()
            except (BrainError,OSError) as exc:QMessageBox.warning(d,'未应用',str(exc))
        combo.currentIndexChanged.connect(refresh);apply.clicked.connect(commit);close.clicked.connect(d.accept);repopulate();d.exec()
        self.review_button.setVisible(bool(tools.stages))
