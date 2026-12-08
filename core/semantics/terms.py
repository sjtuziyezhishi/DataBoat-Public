"""Explicit names improve discovery without changing canonical or scope rules."""
import unicodedata

from .validation import nonempty_text


def alias_key(value):
    nonempty_text(value, 'alias')
    return unicodedata.normalize('NFKC', value).strip().casefold()


def validate_term_metadata(content):
    """Optional new fields are bounded; older content remains compatible."""
    if not isinstance(content, dict):
        return
    if 'aliases' in content:
        aliases = content['aliases']
        if not isinstance(aliases, list) or not 1 <= len(aliases) <= 20:
            raise ValueError('Explicit bounded aliases list required (maximum 20)')
        for alias in aliases:
            nonempty_text(alias, 'alias')
            if len(alias) > 500 or not alias_key(alias):
                raise ValueError('alias must contain at most 500 characters')
    if 'concept_id' in content:
        nonempty_text(content['concept_id'], 'concept_id')
        if len(content['concept_id']) > 500:
            raise ValueError('concept_id must contain at most 500 characters')


def matches_term(record, query):
    """Keep legacy canonical equality; normalize only explicitly listed aliases."""
    if record['term'] == query:
        return True
    content = record.get('content')
    validate_term_metadata(content)
    aliases = content.get('aliases', []) if isinstance(content, dict) else []
    return bool(aliases) and alias_key(query) in {alias_key(value) for value in aliases}
