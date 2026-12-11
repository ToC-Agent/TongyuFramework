"""Native model configuration editor. Keys are write-only account credentials."""
import copy,re,json
from PySide6.QtWidgets import (QDialog,QVBoxLayout,QHBoxLayout,QFormLayout,QLabel,QLineEdit,QComboBox,QCheckBox,QPushButton,QPlainTextEdit,QDialogButtonBox,QMessageBox)

def edit_config(owner,data):
    cfg=copy.deepcopy(data['config']); providers=cfg.setdefault('providers',{});cfg.setdefault('default','qwen');cfg.setdefault('expert_bindings',{});cfg.setdefault('fallback',{})
    dlg=QDialog(owner);dlg.setWindowTitle('配置自定义模型');dlg.resize(680,550)
    layout=QVBoxLayout(dlg);msg=QLabel('个人模型配置 · 保存后同步到云端并立即生效。API Key 留空保留原密钥（地址或协议改变时除外）。自定义地址须为 Brain 可访问的公网 HTTPS 443 端口。');msg.setWordWrap(True);layout.addWidget(msg)
    form=QFormLayout();layout.addLayout(form);existing=QComboBox();form.addRow('已配置模型',existing)
    ident=QLineEdit();protocol=QComboBox();protocol.addItems(['openai','anthropic','gemini']);url=QLineEdit();model=QLineEdit();key=QLineEdit();key.setEchoMode(QLineEdit.EchoMode.Password);key.setPlaceholderText('输入实际 API Key（可选）');local=QCheckBox('清除已保存的 API Key');default=QComboBox()
    for name,w in [('配置 ID',ident),('接口协议',protocol),('Base URL',url),('Model ID',model),('API Key',key),('密钥管理',local),('默认模型',default)]:form.addRow(name,w)
    url.setPlaceholderText('https://api.example.com/v1');model.setPlaceholderText('服务端模型名称')
    bindings=QPlainTextEdit();bindings.setMaximumHeight(75);bindings.setPlainText(json.dumps(cfg['expert_bindings'],ensure_ascii=False,indent=2));form.addRow('专家绑定（JSON）',bindings)
    fallback=QPlainTextEdit();fallback.setMaximumHeight(75);fallback.setPlainText(json.dumps(cfg['fallback'],ensure_ascii=False,indent=2));form.addRow('故障切换（JSON）',fallback)
    row=QHBoxLayout();layout.addLayout(row)
    def refresh(selection=''):
        existing.blockSignals(True);existing.clear();existing.addItem('＋ 新增模型','');default.clear();
        for shared in data.get('shared_models',[{'id':'qwen','model':'Qwen'}]):default.addItem(shared['model']+'（共享）',shared['id'])
        for name,spec in providers.items():existing.addItem(name+' · '+spec['model'],name);default.addItem(name+' · '+spec['model'],name)
        existing.setCurrentIndex(max(0,existing.findData(selection)));default.setCurrentIndex(max(0,default.findData(cfg['default'])));existing.blockSignals(False);fill()
    def fill(*_):
        i=existing.currentData() or '';s=providers.get(i,{})
        ident.setText(i);ident.setReadOnly(bool(i));protocol.setCurrentText(s.get('protocol','openai'));url.setText(s.get('base_url',''));model.setText(s.get('model',''));key.setText(s.get('api_key',''));key.setPlaceholderText('已保存 · 留空保留' if s.get('has_key') else '输入实际 API Key（可选）');local.setChecked(s.get('clear_key',False))
    def upsert():
        name=ident.text().strip();env=key.text().strip();old=existing.currentData()
        if not re.fullmatch(r'[a-zA-Z0-9_-]{1,64}',name) or name in ('qwen','auto') or (not old and name in providers) or not url.text().strip() or not model.text().strip():
            QMessageBox.warning(dlg,'配置无效','检查 ID、HTTPS URL 和 Model ID。');return False
        cfg['default']=default.currentData() or 'qwen';spec={'protocol':protocol.currentText(),'base_url':url.text().strip(),'model':model.text().strip(),'clear_key':local.isChecked()}
        if env:spec['api_key']=env
        if providers.get(name,{}).get('has_key'):spec['has_key']=True
        providers[name]=spec;refresh(name);return True
    def remove():
        name=existing.currentData()
        if not name:return
        if QMessageBox.question(dlg,'删除模型','删除 '+name+' 的配置？')!=QMessageBox.StandardButton.Yes:return
        cfg['default']=default.currentData();providers.pop(name,None)
        if cfg['default']==name:cfg['default']='qwen'
        refresh()
    for title,fn in [('添加 / 更新模型',upsert),('删除选中模型',remove)]:
        b=QPushButton(title);b.clicked.connect(fn);row.addWidget(b)
    existing.currentIndexChanged.connect(fill);refresh()
    buttons=QDialogButtonBox(QDialogButtonBox.StandardButton.Save|QDialogButtonBox.StandardButton.Cancel);layout.addWidget(buttons);buttons.rejected.connect(dlg.reject);result=[]
    def save():
        # Apply edits to the currently open form, including a filled new model.
        if ident.text().strip() and not upsert():return
        try:
            for name,editor in [('expert_bindings',bindings),('fallback',fallback)]:
                v=json.loads(editor.toPlainText());
                if not isinstance(v,dict) or any(not isinstance(k,str) or not isinstance(x,str) for k,x in v.items()):raise ValueError()
                cfg[name]=v
            cfg['default']=default.currentData() or 'qwen'
        except ValueError:QMessageBox.warning(dlg,'配置无效','专家绑定和故障切换必须为 JSON 字符串映射。');return
        for spec in providers.values():spec.pop('has_key',None)
        result.append(cfg);dlg.accept()
    buttons.accepted.connect(save);dlg.exec();return result[0] if result else None
