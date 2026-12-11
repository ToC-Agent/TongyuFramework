"""Versioned, typed CLI operations. Mirrored on Brain; never accept arbitrary argv.
New shortcuts are checked against the installed CLI help before use.
"""
import json
import re
from datetime import datetime

# id: (Chinese title, CLI command tuple, argument examples/types, fixed flags, write)
# Only supported, explicit actions; no raw API, arbitrary command, bot or --yes.
OPERATIONS = {
 'feishu.doc_create': ('创建云文档', ('docs','+create'), {'content':'Markdown content including title'}, ('--doc-format','markdown'), True),
 'feishu.doc_append': ('追加云文档', ('docs','+update'), {'doc':'docx/wiki URL or token','content':'Markdown content to append'}, ('--command','append','--doc-format','markdown'), True),
 'feishu.doc_replace': ('替换文档文本', ('docs','+update'), {'doc':'docx/wiki URL or token','pattern':'exact old single-line text','content':'new text'}, ('--command','str_replace','--doc-format','markdown'), True),
 'feishu.chat_search': ('搜索群聊', ('im','+chat-search'), {'query':'chat name keyword'}, (), False),
 'feishu.message_search': ('搜索消息', ('im','+messages-search'), {'query':'message keyword'}, ('--page-size','10'), False),
 'feishu.chat_messages': ('读取群聊消息', ('im','+chat-messages-list'), {'chat_id':'oc_chat_id'}, ('--page-size','10'), False),
 'feishu.send_chat': ('发送群聊消息', ('im','+messages-send'), {'chat_id':'oc_chat_id','text':'exact message text'}, (), True),
 'feishu.send_user': ('发送个人消息', ('im','+messages-send'), {'user_id':'ou_user_id','text':'exact message text'}, (), True),
 'feishu.calendar_create': ('创建个人日程', ('calendar','+create'), {'summary':'title','start':'ISO 8601 with timezone','end':'ISO 8601 with timezone'}, (), True),
 'feishu.task_list': ('查询个人待办', ('task','+get-my-tasks'), {}, ('--complete=false',), False),
 'feishu.task_create': ('创建待办', ('task','+create'), {'summary':'task title','description':'task description','assignee':'ou_user_id'}, (), True),
 'feishu.base_tables': ('多维表格列表', ('base','+table-list'), {'base_token':'base token'}, (), False),
 'feishu.base_fields': ('多维表格字段', ('base','+field-list'), {'base_token':'base token','table_id':'tbl_table_id'}, (), False),
 'feishu.base_records': ('多维表格记录', ('base','+record-list'), {'base_token':'base token','table_id':'tbl_table_id','offset':0}, ('--limit','10'), False),
 'feishu.base_create': ('新增多维表格记录', ('base','+record-batch-create'), {'base_token':'base token','table_id':'tbl_table_id','fields':{'field name':'value'}}, (), True),
 'feishu.base_update': ('更新多维表格记录', ('base','+record-batch-update'), {'base_token':'base token','table_id':'tbl_table_id','record_id':'rec_record_id','fields':{'field name':'value'}}, (), True),
 'feishu.sheet_info': ('电子表格结构', ('sheets','+workbook-info'), {'spreadsheet_token':'sheet token'}, (), False),
 'feishu.sheet_read': ('读取电子表格', ('sheets','+cells-get'), {'spreadsheet_token':'sheet token','sheet_id':'sheet id','range':'A1:D10'}, (), False),
 'feishu.sheet_write': ('写入电子表格纯文本', ('sheets','+csv-put'), {'spreadsheet_token':'sheet token','sheet_id':'sheet id','start_cell':'A1','csv':'plain CSV text, no formulas'}, (), True),
 'feishu.slides_read': ('读取飞书幻灯片', ('slides','+xml-get'), {'presentation':'presentation token'}, (), False),
 'feishu.slides_create': ('创建空白飞书幻灯片', ('slides','+create'), {'title':'title'}, (), True),
 'feishu.mail_read': ('读取指定邮件', ('mail','+messages'), {'message_ids':'comma-separated message ids, max 5'}, ('--html=false',), False),
 'feishu.mail_send': ('发送飞书邮件', ('mail','+send'), {'to':'recipient email','subject':'subject','body':'plain text'}, ('--confirm-send',), True),
 'feishu.drive_upload': ('上传工作区文件', ('drive','+upload'), {'path':'relative workspace path','folder_token':'target folder token'}, (), True),
 'feishu.drive_download': ('下载飞书文件到工作区', ('drive','+download'), {'file_token':'Drive file token','path':'new relative workspace path'}, (), True),
 'feishu.wiki_spaces': ('知识库空间', ('wiki','+space-list'), {}, (), False),
 'feishu.wiki_nodes': ('知识库节点', ('wiki','+node-list'), {'space_id':'numeric space id'}, (), False),
 'feishu.contact_search': ('通讯录查找', ('contact','+search-user'), {'query':'name keyword'}, (), False),
 'feishu.approval_list': ('审批待办查询', ('approval','tasks','query'), {}, ('--params','{"topic":"1"}'), False),
 'feishu.okr_cycles': ('查询 OKR 周期', ('okr','+cycle-list'), {'user_id':'ou_user_id'}, (), False),
}
WRITE_TOOLS = frozenset(k for k,v in OPERATIONS.items() if v[-1])
EXAMPLES = {k:v[2] for k,v in OPERATIONS.items()}


def plain(value, limit=8000, empty=False):
    if not isinstance(value,str) or len(value)>limit or (not empty and not value.strip()) or any(ord(c)<32 and c not in '\n\t' for c in value) or '\x7f' in value:
        raise ValueError('Invalid text argument')
    # CLI supports @file and stdin expansion for some flags. No local file references.
    if value.lstrip().startswith('@') or value.strip()=='-':raise ValueError('File/stdin references not allowed')
    return value


def token(value, prefix=''):
    if not isinstance(value,str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{1,159}',value) or (prefix and not value.startswith(prefix)):
        raise ValueError('Invalid resource identifier')
    return value


def fields(value):
    # Structured, bounded cell values; no arbitrary API body. Reject file/URL
    # attachment objects: attachment operations require a separate local gate.
    if not isinstance(value,dict) or not 1<=len(value)<=30:raise ValueError('Invalid fields')
    def check(v,depth=0):
        if depth>4:raise ValueError('Nested field data too deep')
        if isinstance(v,str):plain(v,2000,True)
        elif isinstance(v,list):
            if len(v)>30:raise ValueError('Too many cell values')
            for x in v:check(x,depth+1)
        elif v is not None and type(v) not in (int,float,bool):raise ValueError('Only scalar/list cell values supported')
    for k,v in value.items():plain(k,120);check(v)
    data=json.dumps(value,ensure_ascii=False,allow_nan=False)
    if len(data)>10000:raise ValueError('Fields too large')
    return value


def build_args(tool,args,doc_ref):
    if tool not in OPERATIONS or not isinstance(args,dict):raise ValueError('Unknown operation')
    _,cmd,schema,fixed,_=OPERATIONS[tool]
    if set(args)!=set(schema):raise ValueError('Invalid argument keys')
    result=[*cmd,*fixed]
    for k,v in args.items():
        if k=='doc':v=doc_ref(v)
        elif k in ('chat_id','user_id','assignee','table_id','record_id'):
            v=token(v,{'chat_id':'oc_','user_id':'ou_','assignee':'ou_','table_id':'tbl','record_id':'rec'}[k])
        elif k in ('base_token','spreadsheet_token','sheet_id','presentation','file_token','folder_token'):v=token(v)
        elif k=='path':
            # Workspace module independently enforces path scope. No CLI access to this path.
            plain(v,240);continue
        elif k=='message_ids':
            if not isinstance(v,str) or len(v.split(','))>5:raise ValueError('Invalid message IDs')
            v=','.join(token(x) for x in v.split(','))
        elif k=='to':
            if not isinstance(v,str) or not re.fullmatch(r'[A-Za-z0-9_.+%-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,24}',v):raise ValueError('One email address required')
        elif k=='csv':
            import csv,io
            v=plain(v,6000);rows=list(csv.reader(io.StringIO(v),strict=True))
            if not rows or len(rows)>50 or not rows[0] or any(len(r)!=len(rows[0]) or len(r)>20 for r in rows) or any(c.lstrip().startswith(('=','+','-','@')) for r in rows for c in r):raise ValueError('Only small plain-text CSV blocks, no formulas')
        elif k=='space_id':
            if not isinstance(v,str) or not re.fullmatch(r'\d{1,30}',v):raise ValueError('Invalid space id')
        elif k=='offset':
            if type(v) is not int or not 0<=v<=100000:raise ValueError('Invalid offset')
            v=str(v)
        elif k in ('range','start_cell'):
            if not isinstance(v,str) or not re.fullmatch(r'[A-Z]{1,3}[1-9]\d{0,5}(:[A-Z]{1,3}[1-9]\d{0,5})?',v):raise ValueError('Invalid A1 range')
            if k=='start_cell' and ':' in v:raise ValueError('Single cell required')
        elif k in ('start','end'):
            v=plain(v,50);d=datetime.fromisoformat(v.replace('Z','+00:00'))
            if d.utcoffset() is None:raise ValueError('Timezone required')
        elif k=='fields':continue
        else:
            v=plain(v,160 if k in ('query','summary','pattern') else 8000)
            if k=='pattern' and '\n' in v:raise ValueError('Single-line pattern required')
            # Do not allow markdown media or raw markup that could upload local files.
            if k in ('content','description','text','body') and (re.search(r'!\[|<\s*(img|source|file|whiteboard|iframe|audio|video)\b',v,re.I) or re.search(r'\]\(\s*(?:file:|[A-Za-z]:[\\/]|\.\.?[\\/])',v,re.I)):
                raise ValueError('Media/local references are not supported')
        if k=='record_id' and tool=='feishu.base_update':continue
        result.append('--'+k.replace('_','-')+'='+v)
    if tool=='feishu.calendar_create' and datetime.fromisoformat(args['end'].replace('Z','+00:00'))<=datetime.fromisoformat(args['start'].replace('Z','+00:00')):raise ValueError('End must be later than start')
    if 'fields' in args:
        value=fields(args['fields']);body={'create_records':[value]} if tool=='feishu.base_create' else {'update_records':{args['record_id']:value}}
        result.append('--json='+json.dumps(body,ensure_ascii=False,allow_nan=False,separators=(',',':')))
    if tool=='feishu.drive_upload':result.extend(['--file=./upload.bin','--name=upload.bin'])
    elif tool=='feishu.drive_download':result.append('--output=./download.bin')
    return [*result,'--format','json','--as','user']
