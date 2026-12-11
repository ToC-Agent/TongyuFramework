"""Local, user-initiated Feishu registration + OAuth. No model-controlled setup.
All URLs and credentials stay in the local desktop; only existing read tools
send data to Brain after per-task authorization.
"""
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import tempfile
import time
from urllib.parse import urlsplit

from .api import BrainError
from .managed_runtime import ensure_node, is_windows
from .native_feishu import ensure_native
from .settings import config_path
from .feishu_cli import cli_prefix, parse_verified_identity, cli_environment, package_prefix

PACKAGE = '@larksuite/cli@1.0.100'
SCOPES = frozenset({'search:docs:read', 'docx:document:readonly', 'calendar:calendar.event:read'})
MAX_OUTPUT = 2_000_000
# A user chooses one business domain at a time. The CLI resolves its scopes.
# Keep initial base scopes and exact send-as-user scope as separate options.
AUTH_OPTIONS = {
    'basic': ('基础只读权限（文档搜索、读取、日程）', None),
    'docs': ('云文档（包含编辑）', 'docs'),
    'drive': ('云盘文件', 'drive'),
    'base': ('多维表格', 'base'),
    'sheets': ('电子表格', 'sheets'),
    'im': ('消息与群聊', 'im'),
    'send': ('以个人身份发送消息（单独申请）', None),
    'calendar': ('日历与日程', 'calendar'),
    'task': ('待办任务', 'task'),
    'wiki': ('知识库', 'wiki'),
    'contact': ('通讯录', 'contact'),
    'mail': ('邮件', 'mail'),
    'approval': ('审批', 'approval'),
    'slides': ('幻灯片', 'slides'),
    'okr': ('OKR', 'okr'),
}


def auth_flags(option):
    if option not in AUTH_OPTIONS:
        raise BrainError('未知授权范围，未发起授权。')
    if option == 'basic':
        return ['--scope', ' '.join(sorted(SCOPES))]
    if option == 'send':
        return ['--scope', 'im:message.send_as_user']
    return ['--domain', AUTH_OPTIONS[option][1]]


def exit_summary(code):
    # Only fixed descriptions and numeric codes; never expose CLI stderr, URLs,
    # device codes or OAuth credentials in the UI or logs.
    reasons = {1:'API 或权限请求失败',2:'参数或当前 CLI 版本不支持',
               3:'认证失败或申请的权限未全部获批',4:'网络连接失败',
               5:'CLI 内部异常',6:'内容安全限制',10:'CLI 要求额外确认'}
    return 'CLI 退出码 '+str(code)+'：'+reasons.get(code,'未完成授权')



class SetupCancelled(BrainError):
    pass


def authorization_url(value, phase):
    if not isinstance(value, str) or len(value)>8192 or any(ord(c)<33 for c in value) or '\\' in value:
        raise BrainError('飞书返回的授权网址格式不正确。')
    try:
        u=urlsplit(value)
        if u.scheme!='https' or u.username or u.password or u.port not in (None,443) or u.fragment:
            raise ValueError()
        if phase=='app':
            allowed=u.hostname=='open.feishu.cn' and u.path.rstrip('/')=='/page/cli' and bool(u.query)
        else:
            allowed=u.hostname in {'accounts.feishu.cn','open.feishu.cn','passport.feishu.cn'} and bool(u.path and u.query)
        if not allowed:raise ValueError()
    except ValueError:
        raise BrainError('授权链接不是受信任的飞书官方地址，未打开。') from None
    return value


def find_registration_url(data):
    # Only inspect complete lines so a split process write cannot open a truncated code.
    clean=re.sub(r'\x1b\[[0-?]*[ -/]*[@-~]', '', data.decode('utf-8',errors='replace'))
    for line in clean.splitlines():
        for link in re.findall(r'https://[^\s<>"\']+',line):
            try:return authorization_url(link.rstrip('.,);'), 'app')
            except BrainError:continue
    return None


def check_cancel(cancel):
    if cancel.is_set():raise SetupCancelled('已取消飞书连接；未绑定到 Tongyu。')


def _kill(proc):
    if proc.poll() is not None:return
    if os.name=='nt':
        # npm/Node may spawn a child; terminate only this locally started process tree.
        taskkill=Path(os.environ.get('SystemRoot',r'C:\Windows'))/'System32'/'taskkill.exe'
        try:subprocess.run([str(taskkill),'/PID',str(proc.pid),'/T','/F'],stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=8,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        except (OSError,subprocess.TimeoutExpired):pass
    else:
        try:os.killpg(proc.pid,signal.SIGKILL)
        except ProcessLookupError:pass
    if proc.poll() is None:proc.kill()
    proc.wait(timeout=10)


def run_process(argv, config_dir, cancel, timeout, on_app_url=None):
    """Fixed argv, bounded local output, no shell, no raw output in UI errors."""
    check_cancel(cancel)
    env=cli_environment(config_dir)
    with tempfile.TemporaryDirectory(prefix='tongyu-connector-') as cwd:
        out_path=Path(cwd)/'stdout';err_path=Path(cwd)/'stderr'
        with out_path.open('wb') as out, err_path.open('wb') as err:
            try:
                proc=subprocess.Popen(argv,cwd=cwd,env=env,stdin=subprocess.DEVNULL,stdout=out,stderr=err,shell=False,
                                      creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0),start_new_session=os.name!='nt')
            except OSError:raise BrainError('无法启动本地 CLI 或 npm。请检查 Tongyu 专用运行环境和系统权限。') from None
            started=time.monotonic();deadline=started+timeout;opened=False
            def snapshot(path):
                if path.stat().st_size>MAX_OUTPUT:raise BrainError('CLI 输出超限，已停止。')
                with path.open('rb') as f:return f.read(MAX_OUTPUT+1)
            try:
                while proc.poll() is None:
                    check_cancel(cancel)
                    if time.monotonic()>=deadline:
                        raise BrainError('飞书 CLI 当前阶段超时，请检查网络后重试。')
                    if on_app_url and not opened and time.monotonic()-started>=90:
                        raise BrainError('飞书应用初始化未在 90 秒内返回授权链接，请检查 open.feishu.cn 网络后重试。')
                    if out_path.stat().st_size>MAX_OUTPUT or err_path.stat().st_size>MAX_OUTPUT:raise BrainError('CLI 输出超限，已停止。')
                    if on_app_url and not opened:
                        for path in (out_path,err_path):
                            raw=snapshot(path);complete=raw.rsplit(b'\n',1)[0] if b'\n' in raw else b''
                            url=find_registration_url(complete)
                            if url:
                                on_app_url(url);opened=True;break
                    time.sleep(.10)
                check_cancel(cancel)
                stdout, stderr = snapshot(out_path), snapshot(err_path)
                # A fast child may print the link just before exiting.
                if on_app_url and not opened:
                    for raw in (stdout, stderr):
                        url = find_registration_url(raw)
                        if url:
                            on_app_url(url)
                            break
                return proc.returncode,stdout,stderr
            finally:
                if proc.poll() is None:_kill(proc)


def json_result(raw):
    try:r=json.loads(raw.decode('utf-8-sig'))
    except (ValueError,UnicodeError):raise BrainError('飞书 CLI 未返回预期的 JSON，请检查 CLI 版本。') from None
    if not isinstance(r,dict) or r.get('ok') is False:raise BrainError('飞书 CLI 未完成操作。')
    return r


def npm_prefix(cancel=None, progress=None):
    if is_windows():
        if cancel is None or progress is None:raise BrainError('请从连接器启动专用运行环境。')
        node,npm=ensure_node(cancel,progress)
        return [str(node),str(npm)]
    # Non-Windows development only; Windows never depends on system Node.
    node=shutil.which('node.exe' if os.name=='nt' else 'node')
    if not node:raise BrainError('未安装 Node.js。请安装 Node.js LTS（含 npm），重新打开 Tongyu。')
    root=Path(node).resolve().parent
    shim=shutil.which('npm.cmd' if os.name=='nt' else 'npm')
    roots=[root]
    if shim:roots.insert(0,Path(shim).absolute().parent)
    for parent in roots:
        for p in (parent/'node_modules/npm/bin/npm-cli.js',parent/'../lib/node_modules/npm/bin/npm-cli.js'):
            if p.is_file():return [str(Path(node).resolve()),str(p.resolve())]
    if os.name!='nt' and shim and Path(shim).resolve().is_file():return [str(Path(shim).resolve())]
    raise BrainError('未找到 npm。请安装或修复 Node.js LTS 后重启 Tongyu。')


def ensure_cli(config_dir, cancel, progress):
    progress('正在检查飞书 CLI…',None)
    if is_windows():
        # Native release already contains the CLI. Never run npm on Windows.
        return [str(ensure_native(cancel, progress))]
    try:prefix=cli_prefix()
    except BrainError:
        # User has explicitly approved local CLI installation in the connection dialog.
        npm=npm_prefix(cancel,progress)
        check_cancel(cancel)
        progress('正在安装官方飞书 CLI（不修改全局 npm 配置）…',None)
        location=config_path().parent/'connector-tools'/'feishu'
        location.mkdir(parents=True,exist_ok=True)
        code,_,_=run_process([*npm,'install','--prefix',str(location),'--no-audit','--no-fund','--registry=https://registry.npmjs.org/',PACKAGE],None,cancel,300)
        if code:raise BrainError('飞书 CLI 安装失败。请检查 npm 网络、企业策略及安装权限。')
        prefix=package_prefix(location/'node_modules'/'@larksuite'/'cli')
        if not prefix:raise BrainError('飞书 CLI 安装后未找到官方可执行文件。')
    code,_,_=run_process([*prefix,'--version'],config_dir,cancel,20)
    if code:raise BrainError('飞书 CLI 无法启动，请修复本机安装。')
    return prefix


def read_identity(prefix, config_dir, cancel):
    # Verify the actual user separately from the set of granted scopes.
    check_cancel(cancel)
    code,raw,_=run_process([*prefix,'auth','status','--json','--verify'],config_dir,cancel,40)
    if code:raise BrainError('飞书授权状态核验未通过（'+exit_summary(code)+'）。')
    identity=parse_verified_identity(json_result(raw),config_dir)
    if not (set(identity.get('scopes',()))-{'offline_access','openid'}):
        raise BrainError('尚未验证任何业务权限，请连接飞书。')
    return identity


def same_identity(identity, expected_id):
    if expected_id and identity['id'] != expected_id:
        raise BrainError('飞书个人身份已变化。请重新核验并确认账号，不会自动切换身份。')
    return identity


def connect_account(config_dir, cancel, progress, expand=False, option=None, expected_id=None):
    config_dir=Path(config_dir).resolve();config_dir.mkdir(parents=True,exist_ok=True)
    flags=auth_flags(option or ('docs' if expand else 'basic'))
    prefix=ensure_cli(config_dir,cancel,progress)
    if not (config_dir/'config.json').is_file():
        if expected_id:raise BrainError('原有飞书配置不可用，请重新核验。')
        progress('正在生成飞书官方应用创建链接…',None)
        def app_url(url):progress('请在浏览器创建或选择飞书应用。',url)
        code,_,_=run_process([*prefix,'config','init','--new','--brand','feishu','--lang','zh'],config_dir,cancel,620,app_url)
        if code or not (config_dir/'config.json').is_file():raise BrainError('飞书应用配置未完成。请重新连接，确认企业允许创建或选择应用。')
    check_cancel(cancel)
    progress('正在核验已有飞书授权…',None)
    try:previous=read_identity(prefix,config_dir,cancel)
    except SetupCancelled:raise
    except BrainError:previous=None
    if previous is not None:
        same_identity(previous,expected_id)
        if not expand:
            if SCOPES-set(previous.get('scopes',())):
                previous['authorization_partial']=True
                previous['authorization_notice']='部分基础只读权限尚未获批；当前已核验权限仍可使用。'
            return previous
        expected_id=previous['id']
    old_scopes=set(previous.get('scopes',())) if previous else set()
    if expand and option=='basic' and previous:
        missing=SCOPES-old_scopes
        if not missing:
            previous['authorization_notice']='基础只读权限已全部核验，无需重复申请。'
            return previous
        flags=['--scope',' '.join(sorted(missing))]
    issue=None
    try:
        progress('正在发起飞书扩展权限授权…' if expand else '正在发起飞书个人只读授权…',None)
        code,out,_=run_process([*prefix,'auth','login',*flags,'--no-wait','--json'],config_dir,cancel,45)
        if code:raise BrainError('无法发起 OAuth（'+exit_summary(code)+'）。')
        r=json_result(out);url=authorization_url(r.get('verification_url'),'oauth');device=r.get('device_code')
        if not isinstance(device,str) or not device or len(device)>4096 or any(ord(c)<33 for c in device):raise BrainError('飞书未返回有效设备授权码。')
        expires=r.get('expires_in',600)
        if type(expires) not in (int,float) or not 0<expires<=3600:expires=600
        progress('请在飞书网页确认个人授权。',url)
        code,_,_=run_process([*prefix,'auth','login','--device-code='+device,'--json'],config_dir,cancel,min(expires+10,620))
        if code:issue=exit_summary(code)
    except SetupCancelled:raise
    except BrainError as exc:
        issue=str(exc)
    # A failed or partial OAuth attempt may still have stored a valid token.
    # Never use cached scopes after an attempted authorization; reverify.
    progress('正在验证实际飞书用户及权限…',None)
    try:identity=read_identity(prefix,config_dir,cancel)
    except SetupCancelled:raise
    except BrainError as exc:
        raise BrainError((issue+'；' if issue else '')+'未能重新核验有效飞书身份，原有本地配置未删除。'+str(exc)) from None
    same_identity(identity,expected_id);check_cancel(cancel)
    current=set(identity.get('scopes',()))
    missing=sorted(SCOPES-current)
    if expand or issue or missing:
        notice=[]
        if issue:notice.append(issue+'。')
        if expand:notice.append(f'本次核验：新增 {len(current-old_scopes)} 项权限；当前共 {len(current)} 项。')
        if old_scopes-current:notice.append(f'此前的 {len(old_scopes-current)} 项权限当前未核验通过。')
        if missing:notice.append('部分基础只读权限尚未获批，可在能力/授权中单独申请。')
        notice.append('仅使用当前实际核验的权限；未获批的操作仍受飞书限制。')
        identity['authorization_notice']='\n'.join(notice)
        identity['authorization_partial']=bool(issue or missing or old_scopes-current)
    return identity
