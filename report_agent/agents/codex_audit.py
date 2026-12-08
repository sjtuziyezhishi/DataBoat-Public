"""Metadata-only receipts in a caller-owned private audit directory.

New POSIX leaf directories/files use owner-only modes. Windows inherits the
directory's ACL: the caller must supply a privately permissioned audit location.
"""

from dataclasses import asdict
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
from uuid import uuid4


def _input_provenance(prompt):
    """Attest identifiers from the exact serialized prompt, never raw source content."""
    try:
        value = json.loads(prompt.rsplit("\nINPUT JSON:\n", 1)[1])
        context = value.get("context", {})
        evidence = context.get("evidence", {})
        observations = evidence.get("runtime_observations") or {}
        decisions = evidence.get("migration_decisions") or {}
        result = {
            "skills": [{"id": row.get('id'), "version": row.get('version'), "sha256": row.get('sha256')}
                       for row in context.get('experience', {}).get('skills', []) if isinstance(row, dict)],
            "human_guide_ids": [row.get('id') for row in context.get('experience', {}).get('human_guides', []) if isinstance(row, dict)],
            "observation_ids": sorted({row["observation_id"] for row in observations.get("observations", [])
                                       if isinstance(row, dict) and isinstance(row.get("observation_id"), str)}),
            "migration_decision_ids": sorted({row["id"] for row in decisions.get("decisions", [])
                                              if isinstance(row, dict) and isinstance(row.get("id"), str)}),
        }
        for key, source in (("source_sql_sha256", evidence), ("source_catalog_hash", observations),
                            ("source_bundle_hash", observations)):
            digest = source.get(key)
            if isinstance(digest, str) and len(digest) == 64 and all(c in "0123456789abcdef" for c in digest):
                result[key] = digest
        return result
    except (ValueError, IndexError, AttributeError, TypeError):
        return {}


def record_invocation(directory, *, stage, model, prompt, elapsed_seconds,
                      result=None, failure=None):
    if directory is None:
        return
    usage = result.usage if result is not None else getattr(failure, "usage", None)
    payload = {
        "version": 1,
        "recorded_at": datetime.now(timezone.utc).isoformat(),
        "stage": stage,
        "model": model or "codex",
        "status": "succeeded" if result is not None else "failed",
        "error_type": type(failure).__name__ if failure is not None else None,
        "runtime_diagnostic": getattr(failure, 'runtime_diagnostic', None),
        "prompt_utf8_bytes": len(prompt.encode("utf-8")),
        "prompt_sha256": hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
        "input_provenance": _input_provenance(prompt),
        "elapsed_seconds": elapsed_seconds,
        "usage": asdict(usage) if usage is not None else None,
        "cached_input_tokens": result.cached_input_tokens if result is not None else None,
    }
    path = Path(directory) / "invocations"
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    # POSIX permissions; this is not a Windows ACL management operation.
    descriptor = os.open(path / (uuid4().hex + ".json"), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, sort_keys=True)
