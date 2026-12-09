#!/bin/bash
set -euo pipefail

if [[ "$(uname -s)" != Darwin ]]; then
    echo '请在 Mac 本机的“终端”运行此脚本；VS Code Remote SSH 终端运行在 Linux 服务器上。' >&2
    exit 1
fi
cd -- "$(dirname -- "${BASH_SOURCE[0]}")"

tongyu_python="${TONGYU_MAC_PYTHON:-}"
if [[ -z "$tongyu_python" ]]; then
    for candidate in python3.13 python3.12 python3.11 python3; do
        if command -v "$candidate" >/dev/null 2>&1; then
            tongyu_python="$candidate"
            break
        fi
    done
fi
if [[ -z "$tongyu_python" ]] || ! "$tongyu_python" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)'; then
    echo '需要 Python 3.11 或更新版本。可安装 Python 3.13 后重试，或通过 TONGYU_MAC_PYTHON 指定解释器。' >&2
    exit 1
fi
if [[ ! -x desktop/.venv/bin/python ]]; then
    "$tongyu_python" -m venv desktop/.venv
fi
desktop/.venv/bin/python -m pip --isolated install --timeout 120 --retries 5 -r desktop/requirements.txt
cd desktop
.venv/bin/python -c 'import PySide6, httpx, paramiko, keyring, websockets; from tongyu_desktop.settings import Vault; Vault(); print("Desktop dependencies: PASS")'
echo '安装完成。回到包的根目录，运行 bash start-mac.sh。'
