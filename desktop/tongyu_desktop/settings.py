"""Non-secret preferences and Windows Credential Manager, never plaintext secrets."""
import hashlib
import json
import os
from pathlib import Path
from dataclasses import asdict
from .connection import ConnectionSettings


def config_path():
    return Path(os.environ.get('LOCALAPPDATA', str(Path.home() / '.local' / 'share'))) / 'Tongyu' / 'desktop.json'


def load_preferences(path=None):
    path = path or config_path()
    try:
        raw = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(raw, dict):
            raise ValueError('Invalid preferences')
        allowed = {k: raw[k] for k in ('mode', 'host', 'port', 'ssh_user', 'known_hosts', 'brain_url') if k in raw}
        settings = ConnectionSettings(**allowed)
        if not all(isinstance(getattr(settings, key), str) for key in ('mode', 'host', 'ssh_user', 'known_hosts', 'brain_url')) or not isinstance(settings.port, int):
            raise ValueError('Invalid preferences')
        return settings, str(raw.get('username', '')), bool(raw.get('remember', False))
    except (OSError, ValueError, TypeError):
        return ConnectionSettings(), '', False


def save_preferences(settings, username, remember, path=None):
    path = path or config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix('.tmp')
    temp.write_text(json.dumps({**asdict(settings), 'username': username, 'remember': bool(remember)}, indent=2), encoding='utf-8')
    os.replace(temp, path)


def secret_scope(settings, username):
    # No account secrets are persisted for forwarded mode, where the SSH tunnel
    # is not independently authenticated by this application.
    if settings.mode=='https':
        return hashlib.sha256(json.dumps(['https',settings.brain_url.rstrip('/').lower(),username.casefold()]).encode()).hexdigest()
    if settings.mode != 'ssh':
        raise ValueError('Remembering credentials requires verified SSH mode')
    return hashlib.sha256(json.dumps([settings.host.lower(), settings.port, settings.ssh_user, username.casefold()], ensure_ascii=True).encode()).hexdigest()


class Vault:
    def __init__(self):
        if os.name != 'nt':
            raise RuntimeError('Windows Credential Manager is required')
        from keyring.backends.Windows import WinVaultKeyring
        self.backend = WinVaultKeyring()

    def read(self, scope, kind):
        return self.backend.get_password('Tongyu Desktop ' + kind, scope) or ''

    def write(self, scope, kind, value):
        self.backend.set_password('Tongyu Desktop ' + kind, scope, value)

    def forget(self, scope):
        from keyring.errors import PasswordDeleteError
        for kind in ('ssh', 'token'):
            try:
                self.backend.delete_password('Tongyu Desktop ' + kind, scope)
            except PasswordDeleteError:
                pass
