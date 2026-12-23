"""Product-managed Windows Node.js runtime, no system installation or PATH mutation.
Only fixed official downloads, pinned SHA-256, verified before extraction.
No CLI credentials are stored here. All network and disk work runs in the
existing connector worker, not in the Qt event loop.
"""
import hashlib
import os
from pathlib import Path, PurePosixPath
import platform
import shutil
import stat
import subprocess
import tempfile
import time
import zipfile

import httpx
from .api import BrainError
from .settings import config_path

NODE_VERSION = '22.23.5'
# Published Node.js release checksums, not supplied by the download server at run time.
# https://nodejs.org/en/blog/release/v22.23.5
NODE_HASHES = {
    'x64': '4a191082e9706866830379d577d2cc8a50c776fcd9436a8d061b063ed0d9a0e3',
    'arm64': 'c1856817f611738c77534efbff8a5a17990593eab24046bc8d2c23a77a160d13',
}
DOWNLOAD_HOSTS = ('https://nodejs.org/dist', 'https://r2.nodejs.org/download/release')
MAX_ARCHIVE = 100 * 1024**2
MAX_UNPACKED = 350 * 1024**2


def is_windows():
    return os.name == 'nt'


def architecture():
    value = (os.environ.get('PROCESSOR_ARCHITEW6432') or platform.machine()).lower()
    if value in ('amd64', 'x86_64', 'x64'): return 'x64'
    if value in ('arm64', 'aarch64'): return 'arm64'
    raise BrainError('当前 Windows CPU 架构尚不支持飞书托管运行时（需要 x64 或 ARM64）。')


def runtime_root():
    return config_path().parent / 'runtimes' / 'node'


def package_location():
    return config_path().parent / 'connector-tools' / 'feishu'


def runtime_name(arch):
    if arch not in NODE_HASHES: raise BrainError('Unsupported Node architecture.')
    return f'node-v{NODE_VERSION}-win-{arch}'


def runtime_paths(root):
    root = Path(root)
    return root / 'node.exe', root / 'node_modules' / 'npm' / 'bin' / 'npm-cli.js'


def _layout_ready(root):
    node, npm = runtime_paths(root)
    try:
        return (root / '.tongyu-ready').read_text(encoding='ascii') == NODE_VERSION and all(p.is_file() and p.resolve().is_relative_to(root.resolve()) for p in (node,npm))
    except OSError: return False


def installed_node():
    if not is_windows(): return None
    try: root = runtime_root() / runtime_name(architecture())
    except BrainError: return None
    return runtime_paths(root)[0] if _layout_ready(root) else None


def _cancelled(cancel):
    if cancel.is_set():
        # Import at execution time to avoid circular imports.
        from .feishu_setup import SetupCancelled
        raise SetupCancelled('已取消飞书连接；未绑定到 Tongyu。')


def _fetch(url, destination, expected, cancel, progress):
    """TLS verification, bounded stream and deadline. Never accept a bad hash."""
    _cancelled(cancel)
    digest = hashlib.sha256(); size = 0; deadline = time.monotonic() + 300
    with httpx.Client(timeout=httpx.Timeout(20,connect=10),follow_redirects=False,trust_env=True) as client:
        with client.stream('GET', url, headers={'Accept-Encoding':'identity'}) as response:
            response.raise_for_status()
            with destination.open('wb') as f:
                last = -1
                for chunk in response.iter_bytes(chunk_size=128*1024):
                    _cancelled(cancel)
                    if time.monotonic() > deadline: raise BrainError('运行时下载超时。')
                    size += len(chunk)
                    if size > MAX_ARCHIVE: raise BrainError('运行时压缩包大小超限。')
                    f.write(chunk); digest.update(chunk)
                    mb = size // (1024**2)
                    if mb // 4 != last:
                        last=mb//4; progress(f'正在下载 Tongyu 专用运行环境… {mb} MB',None)
    if digest.hexdigest() != expected:
        raise BrainError('Node.js 官方 SHA-256 校验失败，已拒绝安装。')


def _unpack(archive, staging, name, cancel):
    """Reject traversal, alternate streams, symlinks and oversized archive."""
    with zipfile.ZipFile(archive) as z:
        items=z.infolist()
        if len(items)>30000 or sum(x.file_size for x in items)>MAX_UNPACKED:
            raise BrainError('运行时压缩包内容超限。')
        seen=set()
        for item in items:
            _cancelled(cancel)
            rel=PurePosixPath(item.filename)
            if (not rel.parts or rel.parts[0]!=name or rel.is_absolute() or '\\' in item.filename or
                any(p in ('','.','..') or ':' in p or p.endswith(('.', ' ')) for p in rel.parts) or
                stat.S_ISLNK(item.external_attr >> 16)):
                raise BrainError('运行时压缩包包含不安全路径。')
            dst=staging.joinpath(*rel.parts)
            if not dst.resolve().is_relative_to(staging.resolve()):raise BrainError('运行时路径越界。')
            key=str(rel).casefold()
            if key in seen:raise BrainError('运行时压缩包包含重复路径。')
            seen.add(key)
        for item in items:
            _cancelled(cancel)
            dst=staging.joinpath(*PurePosixPath(item.filename).parts)
            if item.is_dir():dst.mkdir(parents=True,exist_ok=True)
            else:
                dst.parent.mkdir(parents=True,exist_ok=True)
                with z.open(item) as src,dst.open('xb') as out:shutil.copyfileobj(src,out,128*1024)
    return staging/name


def _verify(node, npm):
    # No Node options/preload inherited from another app. No shell or global PATH changes.
    env={k:v for k,v in os.environ.items() if k.upper() not in ('NODE_OPTIONS','NODE_PATH')}
    env['PATH']=str(node.parent)+os.pathsep+env.get('PATH','')
    for cmd,expected in (([str(node),'--version'],'v'+NODE_VERSION),([str(node),str(npm),'--version'],None)):
        try:
            p=subprocess.run(cmd,cwd=node.parent,env=env,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=20,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0),shell=False)
        except (OSError,subprocess.TimeoutExpired):raise BrainError('Tongyu 专用运行环境无法启动。请检查本地安全软件或系统权限。') from None
        output=p.stdout.decode('utf-8',errors='replace').strip()
        if p.returncode or not output or (expected is not None and output!=expected):raise BrainError('Tongyu 专用 Node.js/npm 版本自检失败。')


def ensure_node(cancel, progress):
    _cancelled(cancel)
    if not is_windows():raise BrainError('本版本托管 Node.js 仅支持 Windows。')
    arch=architecture();name=runtime_name(arch);base=runtime_root();base.mkdir(parents=True,exist_ok=True)
    final=base/name
    if _layout_ready(final):
        progress('正在复用 Tongyu 专用运行环境…',None)
        node,npm=runtime_paths(final);_verify(node,npm);_cancelled(cancel);return node,npm
    if final.exists():raise BrainError('专用运行环境目录不完整，请联系 Tongyu 开发人员修复；未覆盖现有目录。')
    progress('正在准备 Tongyu 专用运行环境（首次自动下载）…',None)
    with tempfile.TemporaryDirectory(prefix='.node-install-',dir=base) as tmp:
        staging=Path(tmp);archive=staging/(name+'.zip');expected=NODE_HASHES[arch]
        for host in DOWNLOAD_HOSTS:
            try:
                _fetch(f'{host}/v{NODE_VERSION}/{name}.zip',archive,expected,cancel,progress)
                break
            except (httpx.HTTPError,OSError):
                _cancelled(cancel);archive.unlink(missing_ok=True)
        else:raise BrainError('无法下载 Tongyu 专用运行环境。请检查访问 nodejs.org 的网络后点击重试；无需手动安装 Node.js。')
        progress('正在校验并解压专用运行环境…',None)
        try: extracted=_unpack(archive,staging,name,cancel)
        except (OSError,zipfile.BadZipFile):raise BrainError('专用运行环境解压失败，请检查磁盘空间和权限。') from None
        node,npm=runtime_paths(extracted)
        if not node.is_file() or not npm.is_file():raise BrainError('官方运行时缺少 Node.js 或 npm。')
        _verify(node,npm);_cancelled(cancel)
        (extracted/'.tongyu-ready').write_text(NODE_VERSION,encoding='ascii')
        # Another Tongyu process may have completed the same installation.
        try:extracted.rename(final)
        except OSError:
            if not _layout_ready(final):raise BrainError('无法保存专用运行环境；请检查磁盘权限。') from None
    _cancelled(cancel)
    return runtime_paths(final)


def isolated_environment(env):
    """Private npm config/cache. Copy env; never set process or system variables."""
    env={k:v for k,v in env.items() if not k.upper().startswith('NPM_CONFIG_') and k.upper() not in ('NODE_OPTIONS','NODE_PATH','NPM_TOKEN','NODE_AUTH_TOKEN')}
    node=installed_node()
    if node is not None:
        base=package_location();base.mkdir(parents=True,exist_ok=True)
        # Use explicit blank config files outside user's HOME; don't reuse ~/.npmrc.
        cfg=base/'npm-config';cfg.mkdir(parents=True,exist_ok=True)
        for name in ('user.npmrc','global.npmrc'):
            path=cfg/name
            if not path.exists():path.touch(exist_ok=True)
        env.update(NPM_CONFIG_USERCONFIG=str(cfg/'user.npmrc'),NPM_CONFIG_GLOBALCONFIG=str(cfg/'global.npmrc'),NPM_CONFIG_CACHE=str(base/'npm-cache'),NPM_CONFIG_PREFIX=str(base/'npm-prefix'),NPM_CONFIG_REGISTRY='https://registry.npmjs.org/',NPM_CONFIG_STRICT_SSL='true')
        env['PATH']=os.pathsep.join((str(node.parent),str(base/'node_modules'/'.bin'),env.get('PATH','')))
    return env
