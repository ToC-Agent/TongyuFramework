"""Local account administration and password-based authentication.

No password, access token, or provider credential is stored in a trace.
Public registration and server-side administration share the same registry.
No username, including owner/admin, grants administrative privileges.
"""
import argparse
import getpass
import hashlib
import os
import re
import secrets
import shutil
import sqlite3
import time
from contextlib import contextmanager, closing
from pathlib import Path

USERNAME = re.compile(r'^[a-zA-Z0-9_.-]{3,48}$')
ACCOUNT_ID = re.compile(r'^[a-f0-9]{32}$')
TOKEN_SECONDS = 24 * 60 * 60
MAX_SESSIONS = 20
ITERATIONS = 600_000


def username_key(username):
    if not USERNAME.fullmatch(username):
        raise ValueError('Username must be 3-48 ASCII letters, digits, dots, underscores or hyphens')
    return username.lower()


def validate_password(password):
    if not 12 <= len(password) <= 128:
        raise ValueError('Password must contain 12-128 characters')


def password_hash(password, salt):
    return hashlib.pbkdf2_hmac('sha256', password.encode('utf-8'), bytes.fromhex(salt), ITERATIONS).hex()


def token_hash(token):
    return hashlib.sha256(token.encode('utf-8')).hexdigest()


def sqlite_backup(source, target):
    source, target = Path(source), Path(target)
    if not source.is_file():
        raise ValueError(f'Database does not exist: {source}')
    fd = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(fd)
    try:
        src = sqlite3.connect(source)
        dst = sqlite3.connect(target)
        try:
            src.backup(dst)
        finally:
            dst.close()
            src.close()
    except BaseException:
        target.unlink(missing_ok=True)
        raise


class AccountRegistry:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.path = self.root / 'accounts.sqlite3'
        self.users_dir = self.root / 'users'

    @contextmanager
    def connect(self):
        c = sqlite3.connect(self.path, timeout=10)
        c.row_factory = sqlite3.Row
        c.execute('PRAGMA foreign_keys=ON')
        c.execute('PRAGMA busy_timeout=10000')
        try:
            with c:
                yield c
        finally:
            c.close()

    def init(self):
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.root.chmod(0o700)
        self.users_dir.mkdir(exist_ok=True, mode=0o700)
        self.users_dir.chmod(0o700)
        fd = os.open(self.path, os.O_CREAT | os.O_RDWR, 0o600)
        os.close(fd)
        self.path.chmod(0o600)
        with self.connect() as c:
            c.execute('PRAGMA journal_mode=WAL')
            c.executescript('''
              CREATE TABLE IF NOT EXISTS accounts (
                id TEXT PRIMARY KEY, username TEXT UNIQUE NOT NULL,
                salt TEXT NOT NULL, password_hash TEXT NOT NULL, created_at INTEGER NOT NULL
              );
              CREATE TABLE IF NOT EXISTS access_tokens (
                digest TEXT PRIMARY KEY, account_id TEXT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
                expires_at INTEGER NOT NULL
              );
              CREATE INDEX IF NOT EXISTS ix_tokens_account ON access_tokens(account_id);
            ''')
            c.execute('DELETE FROM access_tokens WHERE expires_at<=?', (int(time.time()),))

    def db_path(self, account_id):
        if not ACCOUNT_ID.fullmatch(account_id):
            raise ValueError('Invalid account ID')
        return self.users_dir / account_id / 'brain.sqlite3'

    def create(self, username, password, import_legacy=None):
        name = username_key(username)
        validate_password(password)
        salt = secrets.token_hex(16)
        digest = password_hash(password, salt)
        aid = secrets.token_hex(16)
        path = self.db_path(aid)
        path.parent.mkdir(mode=0o700)
        try:
            with self.connect() as c:
                c.execute('BEGIN IMMEDIATE')
                if c.execute('SELECT 1 FROM accounts WHERE username=?', (name,)).fetchone():
                    raise ValueError('Username already exists')
                if import_legacy:
                    if c.execute('SELECT 1 FROM accounts LIMIT 1').fetchone():
                        raise ValueError('Legacy import is only allowed when creating the first account')
                    sqlite_backup(Path(import_legacy).resolve(), path)
                    # Legacy device credentials were not account-scoped; re-enroll devices.
                    with closing(sqlite3.connect(path)) as legacy, legacy:
                        legacy.execute('DELETE FROM devices')
                c.execute('INSERT INTO accounts VALUES (?,?,?,?,?)', (aid, name, salt, digest, int(time.time())))
        except BaseException:
            shutil.rmtree(path.parent, ignore_errors=True)
            raise
        return {'account_id': aid, 'username': name}

    def list(self):
        with self.connect() as c:
            return [dict(r) for r in c.execute('SELECT id AS account_id,username,created_at FROM accounts ORDER BY username')]

    def get(self, account_id):
        with self.connect() as c:
            r = c.execute('SELECT id AS account_id,username FROM accounts WHERE id=?', (account_id,)).fetchone()
        return dict(r) if r else None

    def login(self, username, password):
        name = username_key(username)
        with self.connect() as c:
            row = c.execute('SELECT * FROM accounts WHERE username=?', (name,)).fetchone()
        # Even an unknown username incurs the same password KDF.
        salt = row['salt'] if row else '0' * 32
        expected = row['password_hash'] if row else '0' * 64
        matches = secrets.compare_digest(password_hash(password, salt), expected)
        if not row or not matches:
            return None
        raw = secrets.token_urlsafe(32)
        expires = int(time.time()) + TOKEN_SECONDS
        with self.connect() as c:
            c.execute('BEGIN IMMEDIATE')
            current = c.execute('SELECT password_hash FROM accounts WHERE id=?', (row['id'],)).fetchone()
            if not current or current['password_hash'] != expected:
                return None
            c.execute('DELETE FROM access_tokens WHERE expires_at<=?', (int(time.time()),))
            c.execute('''DELETE FROM access_tokens WHERE account_id=? AND digest NOT IN
                (SELECT digest FROM access_tokens WHERE account_id=? ORDER BY expires_at DESC,rowid DESC LIMIT ?)''',
                (row['id'], row['id'], MAX_SESSIONS - 1))
            c.execute('INSERT INTO access_tokens VALUES (?,?,?)', (token_hash(raw), row['id'], expires))
        return {'account_id': row['id'], 'username': name, 'access_token': raw, 'token_type': 'bearer', 'expires_at': expires}

    def authenticate(self, token):
        if not 32 <= len(token) <= 128:
            return None
        with self.connect() as c:
            r = c.execute('''SELECT a.id AS account_id,a.username,t.expires_at FROM access_tokens t
                          JOIN accounts a ON a.id=t.account_id WHERE t.digest=? AND t.expires_at>?''',
                          (token_hash(token), int(time.time()))).fetchone()
        return dict(r) if r else None

    def logout(self, token):
        with self.connect() as c:
            c.execute('DELETE FROM access_tokens WHERE digest=?', (token_hash(token),))

    def reset_password(self, username, password):
        name = username_key(username)
        validate_password(password)
        salt = secrets.token_hex(16)
        digest = password_hash(password, salt)
        with self.connect() as c:
            c.execute('BEGIN IMMEDIATE')
            row = c.execute('SELECT id FROM accounts WHERE username=?', (name,)).fetchone()
            if not row:
                raise ValueError('Account not found')
            c.execute('UPDATE accounts SET salt=?,password_hash=? WHERE id=?', (salt, digest, row['id']))
            c.execute('DELETE FROM access_tokens WHERE account_id=?', (row['id'],))

    def revoke_sessions(self, username):
        name = username_key(username)
        with self.connect() as c:
            c.execute('DELETE FROM access_tokens WHERE account_id IN (SELECT id FROM accounts WHERE username=?)', (name,))


def prompt_password():
    password = getpass.getpass('Password (12-128 characters): ')
    confirm = getpass.getpass('Confirm password: ')
    if password != confirm:
        raise ValueError('Passwords do not match')
    validate_password(password)
    return password


def main():
    from .config import ACCOUNTS_DIR
    p = argparse.ArgumentParser(description='Tongyu server-side account administration')
    sub = p.add_subparsers(dest='action', required=True)
    create = sub.add_parser('create')
    create.add_argument('username')
    create.add_argument('--import-legacy', type=Path)
    sub.add_parser('list')
    for action in ('reset-password', 'revoke-sessions'):
        sub.add_parser(action).add_argument('username')
    args = p.parse_args()
    os.umask(0o077)
    registry = AccountRegistry(ACCOUNTS_DIR)
    registry.init()
    try:
        if args.action == 'create':
            result = registry.create(args.username, prompt_password(), args.import_legacy)
            print('Account created:', result['username'], '| ID:', result['account_id'])
        elif args.action == 'list':
            for row in registry.list():
                print(row['username'], row['account_id'])
        elif args.action == 'reset-password':
            registry.reset_password(args.username, prompt_password())
            print('Password reset. Existing account access tokens revoked.')
        elif args.action == 'revoke-sessions':
            registry.revoke_sessions(args.username)
            print('Account access tokens revoked.')
    except (ValueError, OSError, sqlite3.Error) as exc:
        raise SystemExit(str(exc)) from None


if __name__ == '__main__':
    main()
