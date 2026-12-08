"""Validate operator-owned display labels before starting the HTML workspace."""
import json
import re


_CJK = re.compile(r'[\u3400-\u9fff\U00020000-\U000323af]')
_INVALID_DISPLAY = re.compile(r'[\x00-\x1f\x7f-\x9f\ud800-\udfff\ufeff\ufffd]')


def _looks_like_misdecoded_utf8(label):
    # A file can be valid UTF-8 after a different decoder corrupted its text.
    # Detect reversible, shorter Chinese labels without rewriting any value.
    for codec in ('gb18030', 'cp1252', 'latin-1'):
        try:
            original = label.encode(codec).decode('utf-8')
        except UnicodeError:
            continue
        if len(original) < len(label) and _CJK.search(original):
            return True
    return False


def _validate_display_label(label, field):
    if (not isinstance(label, str) or not label.strip() or _INVALID_DISPLAY.search(label)
            or _looks_like_misdecoded_utf8(label)):
        raise ValueError(f'{field} contains invalid display text or likely misdecoded UTF-8')


def load_portal_configuration(path):
    try:
        config = json.loads(path.read_text(encoding='utf-8-sig'))
    except UnicodeDecodeError:
        raise ValueError('HTML workspace configuration must be UTF-8') from None
    for username, account in config['accounts'].items():
        _validate_display_label(account.get('reviewer'), f'accounts.{username}.reviewer')
        if account.get('role') not in {'admin','operator','finance','it'} or not all(
                account.get(key) for key in ('hash','salt')):
            raise ValueError('Explicit role-bound password hashes required')
    for profile_id, profile in config['profiles'].items():
        prefix = f'profiles.{profile_id}'
        _validate_display_label(profile.get('label'), f'{prefix}.label')
        if profile.get('organization'):
            _validate_display_label(profile['organization'], f'{prefix}.organization')
        for index, field in enumerate(profile.get('example_fields', [])):
            for key in ('label', 'meaning'):
                if field.get(key):
                    _validate_display_label(field[key], f'{prefix}.example_fields[{index}].{key}')
    return config
