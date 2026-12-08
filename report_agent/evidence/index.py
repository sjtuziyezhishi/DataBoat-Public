"""Sanitized, deterministic metadata index for enterprise evidence."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import hashlib
import json
from pathlib import Path
from typing import Mapping

from report_agent.domain.validation import require_text, tuple_of_text


class EvidenceIndexFingerprintMismatch(ValueError):
    """A declared index checksum conflicts with its canonical contents."""


def _digest(value) -> str:
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class EvidenceRecord:
    ref_id: str
    source: str
    name: str
    display_name: str
    parent_ref: str
    terms: tuple[str, ...]
    relation_refs: tuple[str, ...]
    source_hash: str

    def __post_init__(self):
        for name in ("ref_id", "source", "name", "display_name", "source_hash"):
            require_text(getattr(self, name), name)
        object.__setattr__(self, "terms", tuple(sorted(set(tuple_of_text(self.terms, "terms")))))
        object.__setattr__(
            self, "relation_refs", tuple(sorted(set(tuple_of_text(self.relation_refs, "relation_refs"))))
        )


@dataclass(frozen=True)
class NormalizedEvidenceIndex:
    version: int
    records: tuple[EvidenceRecord, ...]
    source_hashes: Mapping[str, str]
    config: Mapping[str, object]
    index_hash: str = field(init=False)

    def __post_init__(self):
        if self.version != 1:
            raise ValueError("unsupported evidence index version")
        records = tuple(sorted(self.records, key=lambda item: item.ref_id))
        refs = [record.ref_id for record in records]
        if len(refs) != len(set(refs)):
            raise ValueError("duplicate evidence ref")
        known = set(refs)
        if any(set(record.relation_refs) - known for record in records):
            raise ValueError("dangling evidence relation")
        hashes = dict(sorted(self.source_hashes.items()))
        if not hashes or any(not key.strip() or not value.strip() for key, value in hashes.items()):
            raise ValueError("source hashes must be non-empty")
        object.__setattr__(self, "records", records)
        object.__setattr__(self, "source_hashes", hashes)
        object.__setattr__(self, "config", dict(sorted(self.config.items())))
        object.__setattr__(self, "index_hash", _digest(self._canonical()))

    def _canonical(self):
        return {
            "version": self.version,
            "records": [asdict(record) for record in self.records],
            "source_hashes": dict(self.source_hashes),
            "config": dict(self.config),
        }

    def to_dict(self):
        return {**self._canonical(), "index_hash": self.index_hash}

    def save(self, path: str | Path):
        Path(path).write_text(
            json.dumps(self.to_dict(), ensure_ascii=False, sort_keys=True, indent=2) + "\n",
            encoding="utf-8",
        )

    @classmethod
    def from_dict(cls, value):
        if not isinstance(value, dict):
            raise ValueError("evidence index must be an object")
        expected = {"version", "records", "source_hashes", "config", "index_hash"}
        if set(value) != expected:
            raise ValueError("invalid evidence index fields")
        records = tuple(EvidenceRecord(**record) for record in value["records"])
        result = cls(value["version"], records, value["source_hashes"], value["config"])
        if result.index_hash != value["index_hash"]:
            raise EvidenceIndexFingerprintMismatch("evidence index hash mismatch")
        return result

    @classmethod
    def load(cls, path: str | Path):
        try:
            value = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError("cannot load evidence index") from exc
        return cls.from_dict(value)
