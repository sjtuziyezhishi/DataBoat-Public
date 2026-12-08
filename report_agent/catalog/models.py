import hashlib
import json
from dataclasses import dataclass, field
from typing import Mapping

from report_agent.domain.validation import require_text, tuple_of_text


@dataclass(frozen=True)
class SchemaSnapshot:
    datasource: str
    version: str
    entities: Mapping[str, Mapping[str, str]]
    relations: tuple[tuple[str, str], ...]
    schema_hash: str = field(init=False)

    def __post_init__(self):
        require_text(self.datasource, "datasource"); require_text(self.version, "version")
        canonical = json.dumps({"datasource": self.datasource, "entities": self.entities, "relations": self.relations}, sort_keys=True, separators=(",", ":"))
        object.__setattr__(self, "schema_hash", hashlib.sha256(canonical.encode()).hexdigest())


@dataclass(frozen=True)
class SchemaGraph:
    """Deterministic graph view over exactly one datasource snapshot."""

    snapshot: SchemaSnapshot

    @property
    def datasource(self) -> str:
        return self.snapshot.datasource

    @property
    def schema_hash(self) -> str:
        return self.snapshot.schema_hash

    def entities(self) -> tuple[str, ...]:
        return tuple(sorted(self.snapshot.entities))

    def fields(self, entity: str) -> dict[str, str]:
        return dict(self.snapshot.entities[entity])

    def neighbors(self, entity: str) -> tuple[str, ...]:
        related: set[str] = set()
        for left, right in self.snapshot.relations:
            left_entity, right_entity = left.split(".", 1)[0], right.split(".", 1)[0]
            if left_entity == entity:
                related.add(right_entity)
            if right_entity == entity:
                related.add(left_entity)
        return tuple(sorted(related))


@dataclass(frozen=True)
class MappingEvidence:
    mapping_id: str
    source_ref: str
    target_refs: tuple[str, ...]
    kind: str
    conditions: tuple[str, ...]
    provenance_refs: tuple[str, ...]
    confidence: float
    human_approved: bool = False
    reviewer_id: str = ""

    def __post_init__(self):
        require_text(self.mapping_id, "mapping_id"); require_text(self.source_ref, "source_ref")
        if self.kind not in {"exact", "transformed", "split", "merged", "contextual", "inferred"}:
            raise ValueError("unsupported mapping kind")
        object.__setattr__(self, "target_refs", tuple_of_text(self.target_refs, "target_refs"))
        object.__setattr__(self, "conditions", tuple_of_text(self.conditions, "conditions"))
        object.__setattr__(self, "provenance_refs", tuple_of_text(self.provenance_refs, "provenance_refs"))
        if not 0 <= self.confidence <= 1: raise ValueError("confidence must be between 0 and 1")
        if self.human_approved and not self.reviewer_id.strip():
            raise ValueError("human-approved mapping requires reviewer evidence")
