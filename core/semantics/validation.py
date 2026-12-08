"""Canonical fingerprints shared with the legacy artifact contract."""
import hashlib
import json
import math
import re


def canonical_json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def fingerprint(value):
    return hashlib.sha256(canonical_json(value).encode('utf8')).hexdigest()


def nonempty_text(value, name):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f'{name} must be a nonempty string')


def sha256_text(value):
    if not isinstance(value, str) or not re.fullmatch('[0-9a-f]{64}', value):
        raise ValueError('Expected lowercase SHA256')


def bounded_json(value, *, byte_limit=65536):
    """Reject unsupported/nonfinite data before hashing or model transmission."""
    def check(item, depth):
        if depth > 20:
            raise ValueError('Knowledge JSON depth budget exceeded')
        if type(item) is dict:
            for key, child in item.items():
                if not isinstance(key, str):
                    raise ValueError('Knowledge JSON object keys must be strings')
                check(child, depth+1)
        elif type(item) is list:
            for child in item:
                check(child, depth+1)
        elif type(item) is float:
            if not math.isfinite(item):
                raise ValueError('Knowledge JSON numbers must be finite')
        elif item is not None and type(item) not in {str, int, bool}:
            raise ValueError('Knowledge must contain JSON values only')
    check(value, 0)
    try:
        encoded = canonical_json(value)
        if len(encoded.encode('utf8')) > byte_limit:
            raise ValueError('Knowledge JSON byte budget exceeded')
    except (TypeError, OverflowError, RecursionError, UnicodeError) as exc:
        raise ValueError('Invalid bounded JSON') from exc
    return json.loads(encoded)
