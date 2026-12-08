"""Server-owned registration of immutable, independently reviewable candidates."""
import hashlib,json
from pathlib import Path

def registered_review_candidate(root: Path, key: str, sha: str):
    """Return a registered identity only while its actual CPT still matches."""
    if not isinstance(key,str) or not isinstance(sha,str):
        return None
    try:
        root=Path(root).resolve()
        registry=json.loads((root/'review-candidates.json').read_text(encoding='utf8'))
        entry=registry.get(key)
        if not isinstance(entry,dict) or entry.get('cpt_sha256')!=sha:
            return None
        target=(root/entry['cpt_file']).resolve()
        if not target.is_relative_to(root) or not target.is_file():
            return None
        if hashlib.sha256(target.read_bytes()).hexdigest()!=sha:
            return None
        return key,sha
    except (OSError,ValueError,KeyError,TypeError):
        return None
