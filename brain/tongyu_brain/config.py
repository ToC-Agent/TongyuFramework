import os
from pathlib import Path
from dotenv import dotenv_values

ROOT_DIR = Path(__file__).resolve().parent.parent
ENV_FILE = Path(os.getenv('TONGYU_ENV_FILE', str(ROOT_DIR / '.env'))).expanduser().resolve()
config = dotenv_values(ENV_FILE, interpolate=False)


def setting(name, default=None):
    value = os.environ.get(name, config.get(name, default))
    return value


APP_NAME = 'Tongyu Brain'
APP_VERSION = '0.5.0'
HOST = '127.0.0.1'
PORT = 18760
QWEN_BASE_URL = setting('QWEN_BASE_URL', 'https://dashscope.aliyuncs.com/compatible-mode/v1').rstrip('/')
QWEN_MODEL = setting('QWEN_MODEL', 'qwen4-max')
QWEN_API_KEY = setting('QWEN_API_KEY', '') or ''
TONGYU_API_TOKEN = setting('TONGYU_API_TOKEN', '') or ''
QWEN_TRUST_ENV = str(setting('QWEN_TRUST_ENV', 'false')).lower() in {'true', '1', 'yes'}
DATA_DIR = Path(setting('TONGYU_DATA_DIR', str(ROOT_DIR / 'data'))).expanduser().resolve()
DB_PATH = DATA_DIR / 'tongyu.sqlite3'
ACCOUNTS_DIR = Path(setting('TONGYU_ACCOUNTS_DIR', str(ROOT_DIR / 'data' / 'accounts'))).expanduser().resolve()
CONTEXT_TURNS = 12
MAX_PLAN_STEPS = 6
SYSTEM_PROMPT = (
    '\u4f60\u662f Tongyu\uff0c\u4e00\u4e2a\u4e13\u4e1a\u7684\u4e2a\u4eba\u667a\u80fd\u4f53\u3002'
    '\u63d0\u4f9b\u51c6\u786e\u3001\u53ef\u9760\u3001\u6e05\u6670\u7684\u5e2e\u52a9\u3002'
    '\u4e0d\u8981\u58f0\u79f0\u5df2\u7ecf\u6267\u884c\u672a\u5b8c\u6210\u7684\u64cd\u4f5c\u3002'
)


def validate_config(require_legacy_token=True):
    if not QWEN_API_KEY:
        raise RuntimeError('Set QWEN_API_KEY in the configured env file.')
    if require_legacy_token and len(TONGYU_API_TOKEN) < 24:
        raise RuntimeError('Set a legacy API token for internal compatibility tests.')
    if not QWEN_BASE_URL.startswith('https://'):
        raise RuntimeError('QWEN_BASE_URL must use HTTPS.')
