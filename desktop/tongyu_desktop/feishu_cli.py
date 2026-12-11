"""Local Feishu CLI connector. Typed, confirmed operations; no raw shell/API.
The local connector setup flow installs and authorizes the CLI. Never pass
credentials/status responses to Brain. Recheck user identity before each call.
"""
from .feishu_capabilities import OPERATIONS, WRITE_TOOLS, build_args
from contextlib import nullcontext
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time
from urllib.parse import urlparse
from .api import BrainError
from .managed_runtime import installed_node, isolated_environment, is_windows
from .native_feishu import installed_native


def package_prefix(pkg):
    pkg=Path(pkg)
    try:
        meta=json.loads((pkg/'package.json').read_text(encoding='utf-8'))
        if meta.get('name')!='@larksuite/cli':return None
        # Prefer official binary so cancellation is not limited to a Node wrapper.
        binary=(pkg/'bin'/('lark-cli.exe' if os.name=='nt' else 'lark-cli')).resolve()
        if binary.is_relative_to(pkg.resolve()) and binary.is_file():return [str(binary)]
        node=installed_node() if is_windows() else shutil.which('node')
        entry=meta['bin'] if isinstance(meta['bin'],str) else meta['bin']['lark-cli']
        entry=(pkg/entry).resolve()
        if node and entry.is_relative_to(pkg.resolve()) and entry.suffix=='.js' and entry.is_file():return [str(Path(node).resolve()),str(entry)]
    except (OSError,ValueError,KeyError,TypeError):pass
    return None


def cli_prefix():
    if is_windows():
        native = installed_native()
        if native is not None:
            return [str(native)]
        raise BrainError('未安装已验证的飞书原生 CLI，请点击连接器加号自动准备。')
    from .settings import config_path
    private=config_path().parent/'connector-tools'/'feishu'/'node_modules'/'@larksuite'/'cli'
    prefix=package_prefix(private)
    if prefix:return prefix
    exe=shutil.which('lark-cli.exe') if os.name=='nt' else shutil.which('lark-cli')
    if exe and Path(exe).suffix.lower() not in ('.cmd','.bat','.ps1'):
        return [str(Path(exe).resolve())]
    shim=shutil.which('lark-cli.cmd') if os.name=='nt' else None
    parents=[Path(shim).parent] if shim else []
    if os.name=='nt' and os.environ.get('APPDATA'):parents.append(Path(os.environ['APPDATA'])/'npm')
    for parent in parents:
        prefix=package_prefix(parent/'node_modules'/'@larksuite'/'cli')
        if prefix:return prefix
    raise BrainError('未找到官方 lark-cli。请从 Tongyu 连接器安装。')


def cli_environment(config_dir=None):
    env={k:v for k,v in os.environ.items() if not k.upper().startswith(('TONGYU_','QWEN_','LARKSUITE_CLI_','FEISHU_','LARK_','OPENCLAW_','HERMES_'))}
    env.update(LARKSUITE_CLI_NO_UPDATE_NOTIFIER='1',LARKSUITE_CLI_NO_SKILLS_NOTIFIER='1')
    if config_dir is not None:env['LARKSUITE_CLI_CONFIG_DIR']=str(Path(config_dir).resolve())
    if is_windows():
        return {k:v for k,v in env.items() if not k.upper().startswith('NPM_CONFIG_') and k.upper() not in ('NODE_OPTIONS','NODE_PATH','NPM_TOKEN','NODE_AUTH_TOKEN')}
    return isolated_environment(env)


class FeishuDiagnostic(BrainError):
    def __init__(self, category, code=None, exit_code=None, message=None):
        self.diagnostic={'category':category}
        if type(code) is int and 0<code<10**10:self.diagnostic['code']=code
        if type(exit_code) is int and 0<=exit_code<=255:self.diagnostic['exit_code']=exit_code
        labels={'authentication':'登录已失效','authorization':'缺少权限或资源不可访问','validation':'命令或参数无效','config':'配置不可用','network':'网络请求失败','api':'飞书服务返回错误','policy':'安全策略拒绝','internal':'CLI 内部错误','confirmation':'CLI 需要额外确认','unknown':'未知 CLI 错误'}
        super().__init__(message or ('飞书 CLI：'+labels.get(category,'调用失败')+'；未自动重试。'))


def diagnostic_from_cli(stdout, stderr, exit_code):
    allowed={'authentication','authorization','validation','config','network','api','policy','internal','confirmation'}
    for source in (stderr,stdout):
        text=source.decode('utf-8-sig',errors='replace')
        for candidate in [text,*reversed(text.splitlines()[-20:])]:
            try:obj=json.loads(candidate)
            except (ValueError,TypeError):continue
            error=obj.get('error') if isinstance(obj,dict) and obj.get('ok') is False else None
            if isinstance(error,dict):
                category=error.get('type')
                if isinstance(category,str) and category in allowed:return FeishuDiagnostic(category,error.get('code'),exit_code)
    category={2:'validation',4:'network',5:'internal',6:'policy',10:'confirmation'}.get(exit_code,'unknown')
    return FeishuDiagnostic(category,exit_code=exit_code)


def _execute(prefix, args, timeout=30, config_dir=None, private_dir=None):
    # cwd is a private empty directory, not the workspace. No command shell,
    # no user-provided executable/flags, no auth output or stderr sent to Brain.
    env=cli_environment(config_dir)
    with (tempfile.TemporaryDirectory(prefix='tongyu-feishu-') if private_dir is None else nullcontext(str(private_dir))) as td:
        with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
            try:
                proc=subprocess.Popen([*prefix,*args],cwd=td,env=env,stdin=subprocess.DEVNULL,stdout=out,stderr=err,shell=False,
                    creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
                deadline=time.monotonic()+timeout
                try:
                    while proc.poll() is None:
                        if time.monotonic()>deadline or os.fstat(out.fileno()).st_size>2_000_000 or os.fstat(err.fileno()).st_size>1_000_000 or (private_dir is not None and (Path(td)/'download.bin').exists() and (Path(td)/'download.bin').stat().st_size>4*1024*1024):
                            proc.kill();proc.wait();raise FeishuDiagnostic('network',message='飞书 CLI 超时或输出超限。未自动重试。')
                        time.sleep(.05)
                finally:
                    if proc.poll() is None:proc.kill();proc.wait()
                out.seek(0); data=out.read(2_000_001)
                if proc.returncode!=0:
                    err.seek(0);raise diagnostic_from_cli(data,err.read(1_000_001),proc.returncode)
            except OSError:raise FeishuDiagnostic('config',message='无法启动飞书 CLI。') from None
    if len(data)>2_000_000:raise BrainError('飞书 CLI 输出超限。')
    try:result=json.loads(data.decode('utf-8-sig'))
    except (ValueError,UnicodeError):raise FeishuDiagnostic('internal',message='飞书 CLI 未返回有效 JSON。请检查 CLI 版本。') from None
    if not isinstance(result,dict):raise FeishuDiagnostic('internal',message='飞书 CLI 返回格式无效。')
    if result.get('ok') is False:raise diagnostic_from_cli(data,b'',0)
    return result


def verified_identity(prefix=None,config_dir=None,required_scopes=None):
    prefix=prefix or cli_prefix()
    r=_execute(prefix,['auth','status','--json','--verify'],config_dir=config_dir) if config_dir is not None else _execute(prefix,['auth','status','--json','--verify'])
    return parse_verified_identity(r,config_dir,required_scopes)


def parse_verified_identity(r,config_dir=None,required_scopes=None):
    if not isinstance(r,dict):raise BrainError('飞书授权状态无效。')
    identities=r.get('identities',{});u=identities.get('user',{}) if isinstance(identities,dict) else {}
    if not isinstance(u,dict) or r.get('verified') is not True or not isinstance(u.get('openId'),str) or not re.fullmatch(r'ou_[A-Za-z0-9_-]{4,128}',u['openId']):
        raise FeishuDiagnostic('authentication',message='尚未验证飞书个人身份，请在连接器重新授权。')
    identity={'id':u['openId'],'name':str(u.get('userName') or u['openId'])[:100]}
    if config_dir is not None:
        if r.get('brand')!='feishu' or r.get('identity')!='user' or u.get('verified') is False:raise FeishuDiagnostic('authentication',message='尚未确认飞书个人用户身份。')
        identity['config_dir']=str(Path(config_dir).resolve())
        # CLI status currently provides a whitespace-separated scope string.
        raw=u.get('scope',r.get('scope',''))
        scopes=set(re.split(r'[\s,]+',raw.strip())) if isinstance(raw,str) else set(x for x in raw if isinstance(x,str)) if isinstance(raw,list) else set()
        scopes.discard('')
        identity['scopes']=sorted(scopes)
        if required_scopes and not set(required_scopes)<=scopes:
            raise FeishuDiagnostic('authorization',message='当前飞书操作缺少必要权限：'+', '.join(sorted(set(required_scopes)-scopes))+'。请在能力/授权中补齐。')
    return identity


def doc_ref(value):
    if not isinstance(value,str) or len(value)>512:raise BrainError('无效文档标识。')
    if re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{4,127}',value):return value
    u=urlparse(value)
    host=u.hostname or ''
    if u.scheme!='https' or u.username or u.password or u.port or not (host.endswith('.feishu.cn') or host.endswith('.larksuite.com')) or not re.fullmatch(r'/(docx|wiki)/[A-Za-z0-9_-]{5,128}/?',u.path):raise BrainError('仅支持飞书 docx/wiki 文档链接或 token。')
    return f'https://{host}{u.path}'


def tool_args(tool,args):
    if tool=='feishu.search' and set(args)=={'query'}:
        q=args['query']
        if isinstance(q,str) and 0<len(q.strip())<=30 and not any(ord(c)<32 for c in q):return ['drive','+search','--query='+q,'--page-size','10','--format','json','--as','user']
    if tool=='feishu.fetch' and set(args)=={'doc'}:return ['docs','+fetch','--doc='+doc_ref(args['doc']),'--doc-format','markdown','--format','json','--as','user']
    if tool=='feishu.agenda' and not args:return ['calendar','+agenda','--format','json','--as','user']
    if tool in OPERATIONS:
        try:return build_args(tool,args,doc_ref)
        except (ValueError,TypeError,KeyError):raise BrainError('飞书操作参数不符合白名单。') from None
    raise BrainError('未批准的飞书操作或参数。')


def scrub(value):
    if isinstance(value,dict):return {k:scrub(v) for k,v in value.items() if k.lower().replace('_','') not in {'accesstoken','refreshtoken','appsecret','authorization','password','devicecode','verificationuri','clientsecret','notice'} and k!='_notice'}
    if isinstance(value,list):return [scrub(x) for x in value]
    return value


def compact_search(data):
    if not isinstance(data,dict) or 'results' not in data:return data,False
    results=data['results']
    if results is None and data.get('total')==0:results=[]
    if not isinstance(results,list):return data,False
    rows=[]
    truncated=len(results)>10 or bool(data.get('has_more'))
    for item in results[:10]:
        if not isinstance(item,dict):truncated=True;continue
        meta=item.get('result_meta')
        meta=meta if isinstance(meta,dict) else {}
        row={}
        for key in ('title','title_highlighted','entity_type','entity_id','token','doc_token','url','doc_types','update_time_iso'):
            # Nested metadata carries the URL/type; do not infer IDs from titles.
            value=meta.get(key,item.get(key))
            if isinstance(value,str):
                if len(value)>700:truncated=True;continue
                row[key]=value
            elif isinstance(value,list) and len(value)<=10 and all(isinstance(x,str) and len(x)<=100 for x in value):row[key]=value
        rows.append(row)
    return {'results':rows,'total':data.get('total'),'has_more':data.get('has_more'),'returned_count':len(rows)},truncated


def bounded_result(tool,data):
    data=scrub(data)
    truncated=False
    if tool=='feishu.search':data,truncated=compact_search(data)
    safe=json.dumps(data,ensure_ascii=False)
    if tool=='feishu.search' and isinstance(data,dict) and 'returned_count' in data:
        while data['results'] and (len(safe)>10000 or len(json.dumps({'data':safe,'truncated':True,'source':'Feishu CLI user OAuth'},ensure_ascii=False))>12800):
            data['results'].pop();data['returned_count']=len(data['results']);truncated=True
            safe=json.dumps(data,ensure_ascii=False)
    # Protocol output is a JSON string inside a JSON envelope; cap the encoded
    # size as well as raw text so escaping cannot turn success into a failure.
    size=min(len(safe),10000)
    while True:
        result={'data':safe[:size],'truncated':truncated or size<len(safe),'source':'Feishu CLI user OAuth'}
        if len(json.dumps(result,ensure_ascii=False))<=12800:return result
        size=max(0,size-1000)


def verify_command(prefix, tool, argv, config_dir):
    """Fail closed if the pinned installed CLI doesn't expose this shortcut/flag."""
    cmd=OPERATIONS[tool][1]
    try:
        with tempfile.TemporaryDirectory(prefix='tongyu-help-') as td:
            r=subprocess.run([*prefix,*cmd,'--help'],cwd=td,env=cli_environment(config_dir),stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=10,shell=False,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        help_text=r.stdout.decode('utf-8',errors='replace')
        flags={x.split('=',1)[0] for x in argv[len(cmd):] if x.startswith('--')}
        if r.returncode or not all(re.search(r'(?<![\w-])'+re.escape(flag)+r'(?![\w-])',help_text) for flag in flags):
            raise FeishuDiagnostic('validation',message='当前飞书 CLI 版本不支持该命令或参数；未执行，请查看连接器能力说明。')
    except (OSError,subprocess.TimeoutExpired):raise BrainError('无法验证飞书 CLI 命令帮助；未执行。') from None


class Feishu:
    def __init__(self,identity,gate=None):
        self.identity=dict(identity);self.prefix=cli_prefix();self.config_dir=identity.get('config_dir')
        self.gate=gate;self.write_enabled=gate is not None;self.attempted=set();self.checked=set()
    def check_identity(self,tool=None):
        if self.config_dir:
            # Validate the three original read scopes per operation, not all at
            # once. Extended commands remain subject to CLI/API scope checks.
            required={'feishu.search':{'search:docs:read'},'feishu.fetch':{'docx:document:readonly'},'feishu.agenda':{'calendar:calendar.event:read'}}.get(tool)
            current=verified_identity(self.prefix,config_dir=self.config_dir,required_scopes=required)
        else:current=verified_identity(self.prefix)
        if current['id']!=self.identity['id']:raise FeishuDiagnostic('authentication',message='飞书本机登录身份发生变化；请重新连接。')
    def execute(self,tool,args,private_dir=None):
        try:argv=tool_args(tool,args)
        except BrainError as exc:raise FeishuDiagnostic('validation',message=str(exc)) from None
        if tool in ('feishu.drive_upload','feishu.drive_download'):
            if private_dir is None:raise BrainError('文件传输必须通过授权工作区。')
            if tool=='feishu.drive_upload':
                argv=['--name='+Path(args['path']).name if x=='--name=upload.bin' else x for x in argv]
        if tool in WRITE_TOOLS and (not self.gate or self.gate.closed.is_set()):raise BrainError('当前任务没有飞书写入授权。')
        self.check_identity(tool)
        if tool in OPERATIONS and tool not in self.checked:
            verify_command(self.prefix,tool,argv,self.config_dir);self.checked.add(tool)
        if tool in WRITE_TOOLS:
            if not self.gate:raise BrainError('当前任务仅授权飞书读取，禁止写入。')
            fingerprint=json.dumps([tool,args],sort_keys=True,ensure_ascii=False)
            if fingerprint in self.attempted:raise BrainError('同一写入已经尝试，禁止重复提交。请先核验飞书实际状态。')
            self.gate.approve(OPERATIONS[tool][0],json.dumps({'飞书用户':self.identity['name'],'操作':tool,'完整参数':args},ensure_ascii=False,indent=2))
            self.check_identity(tool)
            if self.gate.closed.is_set():raise BrainError('本次任务的飞书写入授权已关闭。')
            self.attempted.add(fingerprint)
        result=_execute(self.prefix,argv,config_dir=self.config_dir,private_dir=private_dir) if private_dir is not None else (_execute(self.prefix,argv,config_dir=self.config_dir) if self.config_dir else _execute(self.prefix,argv))
        if result.get('identity')!='user' or result.get('ok') is not True:raise FeishuDiagnostic('internal',message='CLI 未确认用户身份或调用成功，结果未上传。')
        return bounded_result(tool,result.get('data'))
