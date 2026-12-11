"""Install the official versioned Windows Go binary, without npm or Node.js.
The only downloadable executable is a fixed official release asset. Verify the
publisher's SHA-256 list before extracting a single regular executable. Never
execute partial downloads, installer scripts, or archives. All work is local.
"""
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import subprocess
import tempfile
import time
from urllib.parse import urljoin, urlsplit
import zipfile

import httpx
from .api import BrainError
from .managed_runtime import architecture, is_windows
from .settings import config_path

VERSION = '1.0.100'
RELEASE = f'https://github.com/larksuite/cli/releases/download/v{VERSION}/'
MAX_ZIP = 80 * 1024**2
MAX_BINARY = 150 * 1024**2
MAX_CHECKSUMS = 64 * 1024
HOSTS = {'github.com', 'release-assets.githubusercontent.com', 'objects.githubusercontent.com', 'github-releases.githubusercontent.com'}


def _cancel(cancel):
    from .feishu_setup import check_cancel
    check_cancel(cancel)


def asset_name(arch):
    if arch not in ('x64', 'arm64'):
        raise BrainError('当前 Windows 架构不支持飞书原生 CLI。')
    return f'lark-cli-{VERSION}-windows-{ "amd64" if arch == "x64" else "arm64" }.zip'


def native_dir(arch):
    return config_path().parent / 'connector-tools' / 'feishu' / 'native' / ('v' + VERSION) / arch


def import_dir():
    # Explicit user-supplied offline release files, never arbitrary Downloads files.
    return config_path().parent / 'connector-tools' / 'feishu' / 'offline-release'


def sha256_file(path, limit, cancel=None):
    h = hashlib.sha256()
    size = 0
    with Path(path).open('rb') as f:
        for chunk in iter(lambda: f.read(128 * 1024), b''):
            if cancel is not None:
                _cancel(cancel)
            size += len(chunk)
            if size > limit:
                raise BrainError('飞书 CLI 文件大小超限。')
            h.update(chunk)
    return h.hexdigest()


def expected_hash(data, name):
    try:
        matches = []
        for line in data.decode('ascii').splitlines():
            match = re.fullmatch(r'([0-9a-fA-F]{64})[ \t]+\*?([^\r\n]+)', line.strip())
            if match and match.group(2) == name:
                matches.append(match.group(1).lower())
        if len(matches) == 1:
            return matches[0]
    except UnicodeError:
        pass
    raise BrainError('飞书官方校验清单中没有唯一有效的 Windows 安装包 SHA-256，未安装。')


def _safe_url(url):
    try:
        p = urlsplit(url)
        return p.scheme == 'https' and p.hostname in HOSTS and p.port in (None, 443) and not p.username and not p.password and not p.fragment
    except ValueError:
        return False


def _download(name, dest, limit, cancel, progress, label, seconds):
    """Explicit proxy-aware TLS download. Bound redirects, read stalls and size."""
    _cancel(cancel)
    deadline = time.monotonic() + seconds
    url = RELEASE + name
    try:
        with httpx.Client(timeout=httpx.Timeout(12, connect=8), trust_env=True, follow_redirects=False) as client:
            for _ in range(6):
                _cancel(cancel)
                if time.monotonic() >= deadline:
                    raise BrainError(f'{label}超时。请检查 GitHub 网络或使用官方离线包。')
                if not _safe_url(url):
                    raise BrainError('飞书 CLI 下载重定向到非受信任站点，已停止。')
                with client.stream('GET', url, headers={'Accept-Encoding': 'identity'}) as response:
                    if response.status_code in (301, 302, 303, 307, 308):
                        url = urljoin(url, response.headers.get('location', ''))
                        continue
                    if response.status_code != 200:
                        raise BrainError(f'{label}失败：HTTP {response.status_code}。请检查 GitHub 网络或使用官方离线包。')
                    total = response.headers.get('content-length', '')
                    total = int(total) if total.isdecimal() else 0
                    if total > limit:
                        raise BrainError('飞书 CLI 下载大小超限。')
                    size = 0
                    last = -1
                    last_time = 0.0
                    with dest.open('xb') as f:
                        for chunk in response.iter_bytes():
                            _cancel(cancel)
                            if time.monotonic() >= deadline:
                                raise BrainError(f'{label}超时。请检查 GitHub 网络或使用官方离线包。')
                            size += len(chunk)
                            if size > limit:
                                raise BrainError('飞书 CLI 下载大小超限。')
                            f.write(chunk)
                            if name.endswith('.zip'):
                                mb = size // 1024**2
                                now = time.monotonic()
                                if mb != last or now - last_time >= 2:
                                    progress(f'正在下载飞书原生 CLI… {size/1024**2:.1f} MB' + (f' / {total/1024**2:.1f} MB' if total else ''), None)
                                    last, last_time = mb, now
                    if not size or (total and size != total):
                        raise BrainError(f'{label}文件不完整，未安装。')
                    return
            raise BrainError('飞书 CLI 下载重定向次数超限。')
    except httpx.HTTPError as exc:
        # Do not expose signed redirect URLs or proxy credentials.
        raise BrainError(f'{label}失败：{type(exc).__name__}。请检查 GitHub 网络或使用官方离线包。') from None
    except OSError:
        raise BrainError(f'{label}失败：本地文件写入异常。请检查磁盘空间或权限。') from None


def _extract(archive, destination, cancel):
    try:
        with zipfile.ZipFile(archive) as z:
            entries = z.infolist()
            if len(entries) > 128 or sum(x.file_size for x in entries) > MAX_BINARY + 10*1024**2:
                raise BrainError('飞书 CLI 压缩包内容超限。')
            matches = []
            for item in entries:
                _cancel(cancel)
                name = PurePosixPath(item.filename)
                if (not name.parts or name.is_absolute() or '\\' in item.filename or
                        any(p in ('', '.', '..') or ':' in p or p.endswith(('.', ' ')) for p in name.parts) or
                        stat.S_ISLNK(item.external_attr >> 16)):
                    raise BrainError('飞书 CLI 压缩包包含不安全路径。')
                if name.name.lower() == 'lark-cli.exe' and not item.is_dir():
                    matches.append(item)
            if len(matches) != 1 or not 0 < matches[0].file_size <= MAX_BINARY:
                raise BrainError('飞书 CLI 压缩包中没有唯一有效的 lark-cli.exe。')
            with z.open(matches[0]) as src, destination.open('xb') as dst:
                if src.read(2) != b'MZ':
                    raise BrainError('飞书 CLI 不是 Windows PE 可执行文件。')
                dst.write(b'MZ')
                size = 2
                for chunk in iter(lambda: src.read(128*1024), b''):
                    _cancel(cancel)
                    size += len(chunk)
                    if size > MAX_BINARY:
                        raise BrainError('飞书 CLI 解压大小超限。')
                    dst.write(chunk)
    except BrainError:
        raise
    except (OSError, zipfile.BadZipFile, RuntimeError):
        raise BrainError('飞书 CLI 压缩包解压失败。未执行文件。') from None


def _version(exe, cancel):
    _cancel(cancel)
    from .feishu_setup import run_process
    code, stdout, stderr = run_process([str(exe), '--version'], None, cancel, 20)
    text = (stdout + b'\n' + stderr).decode('utf-8', errors='replace')
    if code != 0 or not re.search(r'(?<![\w.])v?' + re.escape(VERSION) + r'(?![\w.])', text):
        raise BrainError('飞书原生 CLI 版本自检失败；未启动网页授权。')


def installed_native():
    if not is_windows():
        return None
    try:
        folder = native_dir(architecture())
        exe = folder / 'lark-cli.exe'
        marker = folder / 'verified.json'
        if not exe.is_file() or not marker.is_file() or exe.is_symlink() or marker.is_symlink():
            return None
        if marker.stat().st_size > 4096:
            return None
        meta = json.loads(marker.read_text(encoding='utf-8'))
        if meta.get('version') == VERSION and meta.get('binary_sha256') == sha256_file(exe, MAX_BINARY):
            return exe
    except (OSError, ValueError, TypeError, AttributeError, BrainError):
        pass
    return None


def ensure_native(cancel, progress):
    _cancel(cancel)
    arch = architecture()
    folder = native_dir(arch)
    exe = installed_native()
    if exe is not None:
        progress('正在复用已验证的飞书原生 CLI…', None)
        _version(exe, cancel)
        return exe
    folder.parent.mkdir(parents=True, exist_ok=True)
    if folder.exists():
        # Never execute an incomplete or modified installation. It is safe to
        # rename only our own versioned executable directory, not user profiles.
        if folder.is_symlink() or not folder.resolve().is_relative_to(folder.parent.resolve()):
            raise BrainError('飞书 CLI 安装路径异常，已停止。')
        try:
            folder.rename(folder.with_name(folder.name + '.invalid-' + str(time.time_ns())))
        except OSError:
            raise BrainError('飞书 CLI 旧目录无法安全移开，请关闭其他 Tongyu 实例。') from None
    name = asset_name(arch)
    with tempfile.TemporaryDirectory(prefix='.lark-install-', dir=folder.parent) as tmp:
        staging = Path(tmp)
        manifest = staging / 'checksums.txt'
        archive = staging / name
        offline = import_dir()
        # Offline import is opt-in: both exact release files must be deliberately
        # placed in offline-release by the user. Never look in WorkBuddy or HOME.
        local_manifest, local_archive = offline/'checksums.txt', offline/name
        offline_ready = local_manifest.is_file() and local_archive.is_file()
        if offline_ready:
            progress('正在读取用户提供的飞书官方离线包…', None)
            if local_manifest.stat().st_size > MAX_CHECKSUMS or local_archive.stat().st_size > MAX_ZIP:
                raise BrainError('飞书离线包大小超限。')
            shutil.copyfile(local_manifest, manifest)
            shutil.copyfile(local_archive, archive)
        else:
            progress('正在获取飞书官方 SHA-256 校验清单…', None)
            _download('checksums.txt', manifest, MAX_CHECKSUMS, cancel, progress, '飞书校验清单下载', 35)
        expected = expected_hash(manifest.read_bytes(), name)
        if not offline_ready:
            progress('正在下载飞书原生 CLI（无需 Node.js/npm）…', None)
            _download(name, archive, MAX_ZIP, cancel, progress, '飞书原生 CLI 下载', 120)
        _cancel(cancel)
        progress('正在校验并解压飞书原生 CLI…', None)
        if sha256_file(archive, MAX_ZIP, cancel) != expected:
            raise BrainError('飞书 CLI SHA-256 校验失败，未执行任何下载文件。')
        ready = staging / 'ready'
        ready.mkdir()
        target = ready / 'lark-cli.exe'
        _extract(archive, target, cancel)
        progress('正在验证飞书 CLI 版本…', None)
        _version(target, cancel)
        _cancel(cancel)
        (ready/'verified.json').write_text(json.dumps({'version':VERSION,'archive_sha256':expected,'binary_sha256':sha256_file(target, MAX_BINARY, cancel)}),encoding='utf-8')
        try:
            ready.rename(folder)
        except OSError:
            if installed_native() is None:
                raise BrainError('无法保存飞书原生 CLI，请关闭其他 Tongyu 实例后重试。') from None
    _cancel(cancel)
    exe = installed_native()
    if exe is None:
        raise BrainError('飞书原生 CLI 安装自检失败。')
    return exe
