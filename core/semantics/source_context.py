"""Scoped source-backed semantics, separate from approval and execution authority."""
from copy import deepcopy
from hashlib import sha256
import json
import re

GENERATION_ROLES = frozenset({"monolithic", "planner", "worker", "data_expert"})
_KEYS = {"version", "source", "schema_refs", "topics", "field_bindings", "variants", "view_context", "sha256"}
_FULL_QUERY = re.compile(r"(?is)^\s*(?:select\s+|with\s+\w+\s+as\s*\().*\bfrom\b")


def _strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


def validate_source_context(value, allowed_schema_refs):
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) != _KEYS or value["version"] != 1:
        raise ValueError("Invalid source semantic context envelope")
    body = {key: item for key, item in value.items() if key != "sha256"}
    encoded = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    if len(encoded) > 128000 or sha256(encoded).hexdigest() != value["sha256"]:
        raise ValueError("Source semantic context changed or exceeds bounded input")
    source = value["source"]
    if not isinstance(source, dict) or not re.fullmatch(r"[a-f0-9]{64}", str(source.get("manifest_sha256", ""))):
        raise ValueError("Source semantic context requires version provenance")
    refs = value["schema_refs"]
    if (not isinstance(refs, list) or any(not isinstance(ref, str) for ref in refs)
            or len(refs) != len(set(refs)) or not set(refs) <= set(allowed_schema_refs)):
        raise ValueError("Source semantic context exceeds visible physical schema")
    for key in ("topics", "field_bindings", "variants", "view_context"):
        if not isinstance(value[key], list) or any(not isinstance(row, dict) for row in value[key]):
            raise ValueError("Invalid source semantic records")
    if any(row.get("schema_ref") not in refs for row in value["field_bindings"]):
        raise ValueError("Source semantic field has no registered reference")
    if any(text.startswith('schema:u9:') and text not in refs for text in _strings(body)):
        raise ValueError('Nested source semantic reference exceeds frozen scope')
    if any(_FULL_QUERY.search(text) for text in _strings(body)):
        raise ValueError("Full query text is outside source semantic context")
    return deepcopy(value)
