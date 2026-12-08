"""Linux foreground/background service helper. Never installs dependencies."""
import argparse
import json
import os
from pathlib import Path
import signal
import socket
import sqlite3
import subprocess
import sys
import time
import urllib.request

ROOT = Path(__file__).resolve().parent
RUN = ROOT / 'run'
PID = RUN / 'brain.pid.json'
LOG = RUN / 'brain.log'


def proc_start(pid):
    try:
        stat = Path(f'/proc/{pid}/stat').read_text()
        fields = stat.rsplit(')', 1)[1].split()
        return fields[19] if fields[0] != 'Z' else None
    except (OSError, IndexError):
        return None


def current():
    try:
        info = json.loads(PID.read_text())
        pid = int(info['pid'])
        if pid > 1 and proc_start(pid) == info['start'] and info['start'] is not None:
            return pid
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


def health():
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open('http://127.0.0.1:18760/api/health', timeout=2) as response:
            return json.loads(response.read())
    except Exception:
        return None


def start(env_file, foreground=False):
    if current():
        raise SystemExit('Managed Brain is already running. Use status or stop.')
    if not env_file.is_file():
        raise SystemExit(f'Env file not found: {env_file}')
    # Check before launching; never kill a process that belongs to another service.
    with socket.socket() as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind(('127.0.0.1', 18760))
        except OSError:
            raise SystemExit('Port 18760 is busy. Stop the old foreground service yourself (Ctrl+C).')
    os.umask(0o077)
    env = {**os.environ, 'TONGYU_ENV_FILE': str(env_file)}
    cmd = [sys.executable, '-m', 'uvicorn', 'tongyu_brain.main:app', '--host', '127.0.0.1', '--port', '18760', '--workers', '1', '--ws-max-size', '1048576']
    if foreground:
        return subprocess.call(cmd, cwd=ROOT, env=env)
    RUN.mkdir(mode=0o700, exist_ok=True)
    with LOG.open('ab') as output:
        process = subprocess.Popen(cmd, cwd=ROOT, env=env, stdin=subprocess.DEVNULL,
                                   stdout=output, stderr=subprocess.STDOUT, start_new_session=True)
    started = proc_start(process.pid)
    PID.write_text(json.dumps({'pid': process.pid, 'start': started}))
    for _ in range(40):
        if process.poll() is not None:
            break
        result = health()
        if result and result.get('service') == 'Tongyu Brain' and result.get('version') == '0.5.0':
            print('Tongyu Brain: ONLINE', result)
            print('PID:', process.pid, '| Log:', LOG)
            return 0
        time.sleep(.25)
    if process.poll() is None:
        process.terminate()
    PID.unlink(missing_ok=True)
    raise SystemExit(f'Start failed. Inspect {LOG}')


def stop():
    pid = current()
    if pid is None:
        PID.unlink(missing_ok=True)
        print('Managed Brain is not running.')
        return
    marker = proc_start(pid)
    os.kill(pid, signal.SIGTERM)
    for _ in range(60):
        if proc_start(pid) != marker:
            PID.unlink(missing_ok=True)
            print('Tongyu Brain: STOPPED')
            return
        time.sleep(.25)
    raise SystemExit('Stop still pending. PID retained; inspect the log. No forced kill.')


def backup(env_file, target):
    if current() or health():
        raise SystemExit('Stop Tongyu Brain before taking a complete account backup.')
    os.environ['TONGYU_ENV_FILE'] = str(env_file)
    from tongyu_brain.config import ACCOUNTS_DIR
    from tongyu_brain.accounts import AccountRegistry, sqlite_backup
    registry = AccountRegistry(ACCOUNTS_DIR)
    if not registry.path.is_file():
        raise SystemExit('No account database yet.')
    target = target.resolve()
    os.umask(0o077)
    target.mkdir(mode=0o700, exist_ok=False)
    sqlite_backup(registry.path, target / 'accounts.sqlite3')
    for account in registry.list():
        aid = account['account_id']
        source = registry.db_path(aid)
        if source.is_file():
            destination = target / 'users' / aid / 'brain.sqlite3'
            destination.parent.mkdir(parents=True, mode=0o700)
            sqlite_backup(source, destination)
    if (registry.root / 'public_catalog.json').is_file():
        import shutil
        shutil.copy2(registry.root / 'public_catalog.json',target / 'public_catalog.json')
    print('Account backup:', target)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['start','run','status','stop','backup'])
    parser.add_argument('--env', type=Path, default=ROOT.parent / '.env')
    parser.add_argument('--target', type=Path)
    args = parser.parse_args()
    env_file = args.env.expanduser().resolve()
    if args.action in ('start','run'):
        return start(env_file, args.action == 'run')
    if args.action == 'stop':
        return stop()
    if args.action == 'status':
        print('Managed PID:', current(), '| Health:', health())
    if args.action == 'backup':
        if args.target is None:
            parser.error('backup requires --target')
        backup(env_file, args.target.expanduser())


if __name__ == '__main__':
    sys.exit(main())
