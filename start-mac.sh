#!/bin/bash
set -euo pipefail

if [[ "$(uname -s)" != Darwin ]]; then
    echo '请在 Mac 本机的“终端”启动客户端。' >&2
    exit 1
fi
cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
if [[ ! -x desktop/.venv/bin/python ]]; then
    echo '请先运行 bash install-mac.sh。' >&2
    exit 1
fi
export TONGYU_BRAIN_URL="${TONGYU_BRAIN_URL:-https://c-2128747457310965762.zzai.scnet.cn:58043}"
cd desktop
exec .venv/bin/python -m tongyu_desktop "$@"
