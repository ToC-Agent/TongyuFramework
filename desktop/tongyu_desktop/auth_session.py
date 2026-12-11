"""Feishu setup state and diagnostics, deliberately independent of Qt."""
import os
import threading
import webbrowser
from datetime import datetime
from queue import SimpleQueue, Empty
from urllib.parse import urlsplit

from .feishu_setup import connect_account, authorization_url, check_cancel
from .settings import config_path

_LOG_LOCK = threading.Lock()
_STAGES = {
    '正在获取飞书官方 SHA-256 校验清单…': 'native_manifest',
    '正在下载飞书原生 CLI（无需 Node.js/npm）…': 'native_download_start',
    '正在校验并解压飞书原生 CLI…': 'native_unpack',
    '正在验证飞书 CLI 版本…': 'native_version_check',
    '正在复用已验证的飞书原生 CLI…': 'native_reuse',
    '正在读取用户提供的飞书官方离线包…': 'native_offline_import',
    '正在准备 Tongyu 专用运行环境（首次自动下载）…': 'runtime_prepare',
    '正在复用 Tongyu 专用运行环境…': 'runtime_reuse',
    '正在校验并解压专用运行环境…': 'runtime_unpack',
    '正在检查飞书 CLI…': 'cli_check',
    '正在安装官方飞书 CLI（不修改全局 npm 配置）…': 'cli_install',
    '正在生成飞书官方应用创建链接…': 'app_init',
    '请在浏览器创建或选择飞书应用。': 'app_link_ready',
    '正在核验已有飞书授权…': 'existing_auth_check',
    '正在发起飞书个人只读授权…': 'oauth_init',
    '请在飞书网页确认个人授权。': 'oauth_link_ready',
    '正在验证实际飞书用户及只读权限…': 'identity_check',
    '正在验证实际飞书用户及权限…': 'identity_check',
    '正在发起飞书扩展权限授权…': 'oauth_expand',
}


def auth_log(event):
    # Never include URLs, process output, credentials, account IDs or paths.
    try:
        with _LOG_LOCK:
            path = config_path().parent / 'logs' / 'feishu-connect.log'
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.exists() and path.stat().st_size > 256_000:
                os.replace(path, path.with_suffix('.previous.log'))
            with path.open('a', encoding='utf-8') as stream:
                stream.write(datetime.now().isoformat(timespec='seconds')+' '+event+'\n')
    except OSError:
        pass  # Failure to log must not prevent authorization.


class AuthSession:
    def __init__(self):
        self.cancel = threading.Event()
        self.events = SimpleQueue()

    def progress(self, text, url=None):
        if self.cancel.is_set():
            return
        auth_log(_STAGES.get(text, 'native_download' if text.startswith('正在下载飞书原生 CLI') else 'runtime_download' if text.startswith('正在下载 Tongyu 专用运行环境') else 'progress') + (' url_ready' if url else ''))
        self.events.put((text, url))

    def drain(self):
        while True:
            try:
                text, url = self.events.get_nowait()
            except Empty:
                return
            if not self.cancel.is_set():
                yield text, url

    def request_cancel(self):
        self.cancel.set()
        auth_log('cancel_requested')

    def run(self, config_dir, expand=False, option=None, expected_id=None):
        auth_log('worker_start')
        try:
            kwargs={}
            if expand:kwargs['expand']=True
            if option is not None:kwargs['option']=option
            if expected_id:kwargs['expected_id']=expected_id
            result = connect_account(config_dir, self.cancel, self.progress, **kwargs)
            check_cancel(self.cancel)
            auth_log('identity_verified_partial' if result.get('authorization_partial') else 'identity_verified')
            return result
        except Exception as exc:
            auth_log('worker_failed ' + type(exc).__name__)
            raise
        finally:
            auth_log('worker_end')


def open_authorization_browser(url):
    """Open only previously validated official HTTPS links, without a Qt call."""
    try:
        phase = 'app' if urlsplit(url).path.rstrip('/') == '/page/cli' else 'oauth'
        safe = authorization_url(url, phase)
        if os.name == 'nt':
            os.startfile(safe)
            opened = True
        else:
            opened = bool(webbrowser.open(safe, new=2))
        auth_log('browser_opened' if opened else 'browser_open_failed')
        return opened
    except Exception:
        auth_log('browser_open_failed')
        return False
