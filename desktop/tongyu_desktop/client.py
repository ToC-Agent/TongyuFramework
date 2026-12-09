"""Owner 2: single-worker connection and account lifecycle. GUI never stores account passwords on disk."""
from .connection import Tunnel
from .api import BrainAPI, BrainError
from .settings import Vault, secret_scope, save_preferences, load_preferences


class DesktopClient:
    def __init__(self):
        self.tunnel = None
        self.api = None
        self.scope = None
        self.remember = False
        self.settings = None
        self.username = ''

    def _on_response(self, response):
        # The hook runs for JSON requests, SSE and downloads alike. Never replay
        # a failed write or a partly consumed stream during reconnect.
        if response.status_code != 401 or not self.api or not self.api.token:
            return
        self.api.token = ''
        self.api.identity = None
        self.remember = False
        cleanup_failed = False
        if self.scope:
            try:
                Vault().forget(self.scope, kinds=('token',))
            except Exception:
                cleanup_failed = True
        if self.settings and self.settings.mode != 'dev':
            try:
                save_preferences(self.settings, self.username, False)
            except OSError:
                cleanup_failed = True
        if cleanup_failed:
            raise BrainError('登录已失效；本地自动登录凭据清理未确认，请检查系统凭据库。 HTTP 401')

    def disconnect(self):
        if self.api:
            self.api.close()
            self.api = None
        if self.tunnel:
            self.tunnel.close()
            self.tunnel = None

    def connect(self, settings, username, password, ssh_password, remember=False, automatic=False, register=False):
        self.disconnect()
        self.scope = None
        self.remember = False
        self.settings = settings
        self.username = username
        settings.validate()
        if settings.mode == 'demo':
            from .demo import DemoAPI
            self.api = DemoAPI()
            return {'identity': self.api.identity, 'health': self.api.health(), 'items': [],
                    'warning': '离线演示：不连接服务器、不使用账号、不保存历史。'}
        vault = None
        scope = secret_scope(settings, username) if settings.mode in ('ssh','https') else None
        self.scope = scope
        if remember and scope:
            vault = Vault()
            if settings.mode=='ssh' and not ssh_password:
                ssh_password = vault.read(scope, 'ssh')
        try:
            self.tunnel = Tunnel(settings)
            self.api = BrainAPI(self.tunnel.open(ssh_password))
            self.api.http.event_hooks['response'].append(self._on_response)
            health = self.api.health()
            if settings.mode == 'dev' and not health.get('model','').startswith('OFFLINE MOCK'):
                raise BrainError('本地开发端口不是模拟 Brain。')
            if register:
                if automatic:
                    raise BrainError('注册不能使用自动登录。')
                self.api.register(username,password)
            if automatic:
                if not vault:
                    raise BrainError('没有已保存的登录凭据，请手动登录。')
                token = vault.read(scope, 'token')
                if not token:
                    raise BrainError('没有已保存的登录令牌，请手动登录。')
                identity = self.api.resume(username, token)
            else:
                if not username or not password:
                    raise BrainError('请输入 Tongyu 账号和密码。')
                identity = self.api.login(username, password)
            items = self.api.sessions()
        except BaseException:
            self.disconnect()
            raise
        self.scope = scope
        warning = ''
        try:
            if vault:
                if settings.mode=='ssh': vault.write(scope, 'ssh', ssh_password)
                vault.write(scope, 'token', self.api.token)
                self.remember = True
            elif scope:
                # Opting out clears any previously saved values for this identity.
                Vault().forget(scope)
            if settings.mode != 'dev':
                save_preferences(settings, username, self.remember)
        except Exception:
            self.remember = False
            if scope:
                try:
                    Vault().forget(scope)
                except Exception:
                    warning = '凭据清理未确认，请检查系统凭据库。'
            warning = warning or '未能保存自动登录设置，本次登录仍可使用。'
            try:
                save_preferences(settings, username, False)
            except OSError:
                pass
        return {'identity': identity, 'health': health, 'items': items, 'warning': warning}

    def logout(self):
        if getattr(self.api, 'is_demo', False):
            self.disconnect()
            return '已退出离线演示'
        warnings = []
        try:
            if self.api:
                self.api.logout()
        except Exception:
            warnings.append('无法确认云端令牌已撤销；可由管理员撤销该账号的登录令牌。')
        finally:
            self.disconnect()
        if self.scope:
            try:
                Vault().forget(self.scope)
            except Exception:
                warnings.append('无法确认本地凭据已清除，请在系统凭据库中删除 Tongyu Desktop 条目。')
        self.scope = None
        self.remember = False
        try:
            settings, username, _ = load_preferences()
            save_preferences(settings, username, False)
        except OSError:
            warnings.append('无法更新自动登录偏好。')
        return ' '.join(warnings)
