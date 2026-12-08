"""Immutable evidence snapshots passed between retrieval and report agents."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field

from report_agent.domain.validation import require_non_negative, require_text, tuple_of_text


def _hash(value: dict) -> str:
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class CandidateEvidenceSet:
    report_id: str
    schema_hash: str
    corpus_hash: str
    schema_refs: tuple[str, ...]
    mapping_refs: tuple[str, ...]
    skill_refs: tuple[str, ...]
    probe_refs: tuple[str, ...]
    retrieval_budget: int
    snapshot_hash: str = field(init=False)

    def __post_init__(self) -> None:
        require_text(self.report_id, "report_id")
        require_text(self.schema_hash, "schema_hash")
        require_text(self.corpus_hash, "corpus_hash")
        for name in ("schema_refs", "mapping_refs", "skill_refs", "probe_refs"):
            object.__setattr__(self, name, tuple_of_text(getattr(self, name), name))
        require_non_negative(self.retrieval_budget, "retrieval_budget")
        if self.retrieval_budget == 0:
            raise ValueError("retrieval_budget must be positive")
        canonical = {
            "report_id": self.report_id,
            "schema_hash": self.schema_hash,
            "corpus_hash": self.corpus_hash,
            "schema_refs": self.schema_refs,
            "mapping_refs": self.mapping_refs,
            "skill_refs": self.skill_refs,
            "probe_refs": self.probe_refs,
            "retrieval_budget": self.retrieval_budget,
        }
        object.__setattr__(self, "snapshot_hash", _hash(canonical))

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class EvidenceSelection:
    report_id: str
    candidate_snapshot_hash: str
    selected_schema_refs: tuple[str, ...]
    selected_mapping_refs: tuple[str, ...]
    selected_skill_refs: tuple[str, ...]
    unresolved_questions: tuple[str, ...]
    evidence_refs: tuple[str, ...]

    def __post_init__(self) -> None:
        require_text(self.report_id, "report_id")
        require_text(self.candidate_snapshot_hash, "candidate_snapshot_hash")
        for name in (
            "selected_schema_refs", "selected_mapping_refs", "selected_skill_refs",
            "unresolved_questions", "evidence_refs",
        ):
            object.__setattr__(self, name, tuple_of_text(getattr(self, name), name))

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class EvidencePack:
    report_id: str
    preparation_mode: str
    candidate_snapshot_hash: str
    schema_hash: str
    corpus_hash: str
    candidate_schema_refs: tuple[str, ...]
    candidate_mapping_refs: tuple[str, ...]
    skill_refs: tuple[str, ...]
    selected_schema_refs: tuple[str, ...]
    selected_mapping_refs: tuple[str, ...]
    selected_skill_refs: tuple[str, ...]
    probe_refs: tuple[str, ...]
    unresolved_questions: tuple[str, ...]
    evidence_refs: tuple[str, ...]
    curated_by: str
    version: int = 1
    pack_hash: str = field(init=False)

    def __post_init__(self) -> None:
        require_text(self.report_id, "report_id")
        if self.preparation_mode not in {"expert", "planner_direct"}:
            raise ValueError("preparation_mode must be expert or planner_direct")
        for name in ("candidate_snapshot_hash", "schema_hash", "corpus_hash", "curated_by"):
            require_text(getattr(self, name), name)
        for name in (
            "candidate_schema_refs", "candidate_mapping_refs", "skill_refs",
            "selected_schema_refs", "selected_mapping_refs", "selected_skill_refs", "probe_refs",
            "unresolved_questions", "evidence_refs",
        ):
            object.__setattr__(self, name, tuple_of_text(getattr(self, name), name))
        if not set(self.selected_schema_refs).issubset(self.candidate_schema_refs):
            raise ValueError("selected schema refs must come from frozen candidates")
        if not set(self.selected_mapping_refs).issubset(self.candidate_mapping_refs):
            raise ValueError("selected mapping refs must come from frozen candidates")
        if not set(self.selected_skill_refs).issubset(self.skill_refs):
            raise ValueError("selected skill refs must come from frozen candidates")
        known_evidence = set(
            self.candidate_schema_refs + self.candidate_mapping_refs
            + self.skill_refs + self.probe_refs
        )
        if not set(self.evidence_refs).issubset(known_evidence):
            raise ValueError("evidence refs must come from frozen candidates")
        if self.preparation_mode == "planner_direct" and (
            self.selected_schema_refs or self.selected_mapping_refs
            or self.selected_skill_refs or self.curated_by != "none"
        ):
            raise ValueError("planner_direct evidence must remain uncurated")
        if self.preparation_mode == "expert" and self.curated_by != "data_expert":
            raise ValueError("expert evidence must be curated by data_expert")
        canonical = {
            name: getattr(self, name)
            for name in self.__dataclass_fields__
            if name != "pack_hash"
        }
        object.__setattr__(self, "pack_hash", _hash(canonical))

    @classmethod
    def from_expert(
        cls,
        candidates: CandidateEvidenceSet,
        *,
        selected_schema_refs,
        selected_mapping_refs,
        selected_skill_refs,
        unresolved_questions,
        evidence_refs,
    ) -> "EvidencePack":
        return cls(
            candidates.report_id, "expert", candidates.snapshot_hash,
            candidates.schema_hash, candidates.corpus_hash, candidates.schema_refs,
            candidates.mapping_refs, candidates.skill_refs, tuple(selected_schema_refs),
            tuple(selected_mapping_refs), tuple(selected_skill_refs), candidates.probe_refs,
            tuple(unresolved_questions), tuple(evidence_refs), "data_expert",
        )

    @classmethod
    def for_planner_direct(cls, candidates: CandidateEvidenceSet) -> "EvidencePack":
        return cls(
            report_id=candidates.report_id,
            preparation_mode="planner_direct",
            candidate_snapshot_hash=candidates.snapshot_hash,
            schema_hash=candidates.schema_hash,
            corpus_hash=candidates.corpus_hash,
            candidate_schema_refs=candidates.schema_refs,
            candidate_mapping_refs=candidates.mapping_refs,
            skill_refs=candidates.skill_refs,
            selected_schema_refs=(),
            selected_mapping_refs=(),
            selected_skill_refs=(),
            probe_refs=candidates.probe_refs,
            unresolved_questions=(),
            evidence_refs=tuple(candidates.probe_refs),
            curated_by="none",
        )

    def to_dict(self) -> dict:
        return asdict(self)
