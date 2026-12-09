"""Credential redaction for personal exports and structured integration events."""
import json
import re

REDACTED = '[REDACTED]'
SECRET_KEY = re.compile(
    r'^(?:authorization|proxy_authorization|cookie|set_cookie|password|passwd|pwd|'
    r'.*password|.*password_hash|.*passwd|.*secret|.*secret_key|.*token|.*token_hash|.*api_?key|.*private_key|'
    r'credential|credentials|salt)$', re.I)
ASSIGNMENT = re.compile(
    r'''(?ix)(\b(?:authorization|password|passwd|pwd|[\w-]*secret|[\w-]*token|[\w-]*api[_-]?key)\b["']?\s*[:=]\s*)
    (?:"[^"\r\n]*"|'[^'\r\n]*'|[^\s,;&}\]\r\n]+)''')


def redact(value):
    if isinstance(value, dict):
        return {k: REDACTED if SECRET_KEY.fullmatch(str(k).replace('-', '_')) else redact(v)
                for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact(v) for v in value]
    if not isinstance(value, str):
        return value
    # Some providers put JSON objects inside a string field.
    if value.lstrip().startswith(('{', '[')):
        try:
            return json.dumps(redact(json.loads(value)), ensure_ascii=False)
        except (ValueError, RecursionError):
            pass
    value = re.sub(r'-----BEGIN [^-]*PRIVATE KEY-----.*?-----END [^-]*PRIVATE KEY-----',
                   REDACTED, value, flags=re.S)
    value = re.sub(r'\b(?:Bearer|Basic)\s+[A-Za-z0-9._~+/=-]+', REDACTED, value, flags=re.I)
    value = re.sub(r'\bsk-[A-Za-z0-9_-]{12,}', REDACTED, value)
    value = re.sub(r'(https?://)[^\s/@:]+:[^\s/@]+@', r'\1[REDACTED]@', value)
    return ASSIGNMENT.sub(lambda m: m[1] + REDACTED, value)
