#!/usr/bin/env python3
"""Assemble a complete, runnable Tongyu.app on macOS.

Runs on the GitHub Actions macOS arm64 runner. Unlike the Windows build, macOS
filesystem natively preserves symlinks and POSIX modes, so no VFS emulation is
needed. Inputs are the official Electron zip and python-build-standalone tarball
downloaded by the workflow.
"""
from __future__ import annotations

import argparse
import json
import os
import plistlib
import shutil
import struct
import tarfile
import zipfile
from pathlib import Path

MACOS_VAULT = '''class _PasswordDeleteError(Exception):
    pass


class _KeychainBackend:
    """macOS Keychain backend, via /usr/bin/security (no third-party deps)."""

    @staticmethod
    def _run(args):
        import subprocess
        return subprocess.run(['/usr/bin/security'] + args,
                              capture_output=True, text=True)

    def get_password(self, service, account):
        r = self._run(['find-generic-password', '-s', service, '-a', account, '-w'])
        return r.stdout.rstrip('\\n') if r.returncode == 0 else None

    def set_password(self, service, account, value):
        r = self._run(['add-generic-password', '-U', '-s', service,
                       '-a', account, '-w', value])
        if r.returncode != 0:
            raise RuntimeError('Keychain write failed')

    def delete_password(self, service, account):
        r = self._run(['delete-generic-password', '-s', service, '-a', account])
        if r.returncode != 0:
            raise _PasswordDeleteError('not found')


class Vault:
    def __init__(self):
        if os.name == 'nt':
            from keyring.backends.Windows import WinVaultKeyring
            self.backend = WinVaultKeyring()
        elif sys.platform == 'darwin':
            self.backend = _KeychainBackend()
        else:
            raise RuntimeError('No supported credential store on this platform')

    def read(self, scope, kind):
        return self.backend.get_password('Tongyu Desktop ' + kind, scope) or ''

    def write(self, scope, kind, value):
        self.backend.set_password('Tongyu Desktop ' + kind, scope, value)

    def forget(self, scope):
        for kind in ('ssh', 'token'):
            try:
                self.backend.delete_password('Tongyu Desktop ' + kind, scope)
            except Exception:
                pass
'''

BOOTSTRAP = """
// -- macOS build: seed the WireGuard direct-connection preference (no secrets) --
function seedPrefs(){
 try{
  const fs=require('node:fs');
  const dest=path.join(app.getPath('home'),'.local','share','Tongyu','desktop.json');
  if(fs.existsSync(dest))return;
  const src=path.join(__dirname,'..','default-desktop.json');
  fs.mkdirSync(path.dirname(dest),{recursive:true});
  fs.copyFileSync(src,dest);
 }catch{}
}
"""


def ico_to_icns(ico: Path, out: Path):
    d = ico.read_bytes()
    n = struct.unpack_from('<H', d, 4)[0]
    best = None
    for i in range(n):
        w, h, _c, _r, _planes, _bpp, size, off = struct.unpack_from('<BBBBHHII', d, 6 + 16 * i)
        w, h = w or 256, h or 256
        blob = d[off:off + size]
        if blob[:8] == b'\x89PNG\r\n\x1a\n' and (best is None or w > best[0]):
            best = (w, h, blob)
    if best is None:
        return False
    w, h, png = best
    tag = b'ic07' if w <= 128 else b'ic08' if w <= 256 else b'ic09'
    entry = tag + struct.pack('>I', len(png) + 8) + png
    out.write_bytes(b'icns' + struct.pack('>I', len(entry) + 8) + entry)
    return True


def patch_info_plist(path: Path):
    d = plistlib.loads(path.read_bytes())
    d['CFBundleName'] = 'Tongyu'
    d['CFBundleDisplayName'] = 'Tongyu'
    d['CFBundleIdentifier'] = 'cn.tongyu.desktop'
    d['CFBundleShortVersionString'] = '0.8.23'
    d['CFBundleIconFile'] = 'yunmengze.icns'
    # Must keep the signed helper name; renaming MacOS/Electron breaks its signature.
    d['CFBundleExecutable'] = 'Electron'
    d.pop('ElectronAsarIntegrity', None)
    path.write_bytes(plistlib.dumps(d, fmt=plistlib.FMT_XML, sort_keys=True))


def patch_main(path: Path):
    s = path.read_text(encoding='utf-8')
    s = s.replace("path.join(__dirname,'../dist/assets/yunmengze.ico')",
                  "path.join(__dirname,'../../yunmengze.icns')")
    s = s.replace("function create(){", BOOTSTRAP + "\nfunction create(){")
    s = s.replace("app.whenReady().then(()=>{", "app.whenReady().then(()=>{\n seedPrefs()")
    path.write_text(s, encoding='utf-8')


def patch_settings(path: Path):
    s = path.read_text(encoding='utf-8')
    assert 'class Vault:' in s
    s = s.replace('import os\n', 'import os\nimport sys\n', 1)
    path.write_text(s[:s.index('class Vault:')] + MACOS_VAULT, encoding='utf-8')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--repo', required=True)
    ap.add_argument('--electron-zip', required=True)
    ap.add_argument('--python-tar', required=True)
    ap.add_argument('--out', required=True)          # dmg staging root
    args = ap.parse_args()

    repo = Path(args.repo)
    stage = Path(args.out)
    stage.mkdir(parents=True, exist_ok=True)
    app = stage / 'Tongyu.app'
    res = app / 'Contents' / 'Resources'

    # 1. Official Electron runtime (preserves its own symlinks & modes).
    with zipfile.ZipFile(args.electron_zip) as z:
        for info in z.infolist():
            if not info.filename.startswith('Electron.app/'):
                continue
            name = info.filename[len('Electron.app/'):]
            if not name:
                continue
            target = app / name
            mode = info.external_attr >> 16
            if mode & 0o170000 == 0o120000:           # symlink
                target.parent.mkdir(parents=True, exist_ok=True)
                if target.exists() or target.is_symlink():
                    target.unlink()
                target.symlink_to(z.read(info).decode('utf-8'))
            elif info.filename.endswith('/'):
                target.mkdir(parents=True, exist_ok=True)
                os.chmod(target, (mode & 0o777) or 0o755)
            else:
                if name.endswith('default_app.asar'):
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                with z.open(info) as f, open(target, 'wb') as o:
                    shutil.copyfileobj(f, o)
                os.chmod(target, (mode & 0o777) or (0o755 if mode & 0o111 else 0o644))
    patch_info_plist(app / 'Contents' / 'Info.plist')

    # 2. macOS arm64 Python 3.11 standalone runtime.
    env = res / 'python_env'
    env.mkdir(parents=True, exist_ok=True)
    with tarfile.open(args.python_tar, 'r:gz') as t:
        for m in t.getmembers():
            if not m.name.startswith('python/'):
                continue
            rel = m.name[len('python/'):]
            if not rel:
                continue
            target = env / rel
            if m.issym() or m.islnk():
                target.parent.mkdir(parents=True, exist_ok=True)
                if target.exists() or target.is_symlink():
                    target.unlink()
                if m.issym():
                    target.symlink_to(m.linkname)
                else:
                    shutil.copy2(env / m.linkname, target)
            elif m.isdir():
                target.mkdir(parents=True, exist_ok=True)
                os.chmod(target, m.mode or 0o755)
            elif m.isfile():
                target.parent.mkdir(parents=True, exist_ok=True)
                with t.extractfile(m) as f, open(target, 'wb') as o:
                    shutil.copyfileobj(f, o)
                os.chmod(target, m.mode or 0o644)

    # 3. Core client code.
    src = repo / 'desktop-client'
    dst_app = res / 'app'
    dst_app.mkdir(parents=True, exist_ok=True)
    (res / 'desktop').mkdir(parents=True, exist_ok=True)
    for name in ('bridge.py', 'extra.py', 'metrics.py', 'package.json'):
        shutil.copy2(src / 'app' / name, dst_app / name)
    shutil.copytree(src / 'app' / 'electron', dst_app / 'electron', dirs_exist_ok=True)
    shutil.copytree(src / 'app' / 'dist', dst_app / 'dist', dirs_exist_ok=True)
    shutil.copytree(src / 'desktop' / 'tongyu_desktop', res / 'desktop' / 'tongyu_desktop',
                    ignore=shutil.ignore_patterns('__pycache__', '*.pyc'), dirs_exist_ok=True)
    patch_main(dst_app / 'electron' / 'main.cjs')
    patch_settings(res / 'desktop' / 'tongyu_desktop' / 'settings.py')
    client = res / 'desktop' / 'tongyu_desktop' / 'client.py'
    t = client.read_text(encoding='utf-8')
    client.write_text(t.replace('Windows 凭据管理器', '系统凭据存储')
                       .replace('Windows 凭据', '系统凭据'), encoding='utf-8')
    (dst_app / 'default-desktop.json').write_text(json.dumps({
        'mode': 'https', 'host': '', 'port': 58222, 'ssh_user': '',
        'known_hosts': '~/.ssh/known_hosts',
        'brain_url': 'http://192.168.100.202:18760',
        'username': '', 'remember': False
    }, indent=2), encoding='utf-8')

    # 4. App icon.
    ico = src / 'app' / 'dist' / 'assets' / 'yunmengze.ico'
    assert ico_to_icns(ico, res / 'yunmengze.icns'), 'icon conversion failed'

    # 5. Keep only what runs; drop packaging tools and Windows-only helpers.
    sp = env / 'lib' / 'python3.11' / 'site-packages'
    for name in ('pip', 'setuptools'):
        shutil.rmtree(sp / name, ignore_errors=True)
    for p in sp.glob('*.dist-info'):
        if p.name.startswith(('pip-', 'setuptools-')):
            shutil.rmtree(p, ignore_errors=True)
    for p in sorted(env.rglob('*'), key=lambda x: len(x.parts), reverse=True):
        if p.is_dir() and p.name == '__pycache__':
            shutil.rmtree(p, ignore_errors=True)
        elif p.is_file() and p.suffix.lower() in ('.exe', '.dll', '.pdb', '.bat', '.cmd', '.pyc', '.gz'):
            p.unlink(missing_ok=True)

    # 6. Drag-and-drop install shortcut (standard DMG convention).
    link = stage / 'Applications'
    if link.exists() or link.is_symlink():
        link.unlink()
    link.symlink_to('/Applications')

    print(f'assembled {app}')
    print('  symlinks:', sum(1 for p in app.rglob('*') if p.is_symlink()))


if __name__ == '__main__':
    main()
