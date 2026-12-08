"""Prepare frozen evidence with or without an independent Data Expert."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Protocol

from report_agent.agents.base import AgentResult, DeterministicHardFailure
from report_agent.domain.artifacts import ModelUsage
from report_agent.evidence.models import CandidateEvidenceSet, EvidencePack, EvidenceSelection


class DataPreparationMode(str, Enum):
    EXPERT = "expert"
    PLANNER_DIRECT = "planner_direct"


class EvidenceRetriever(Protocol):
    def retrieve(self, report_id: str, request_text: str) -> CandidateEvidenceSet: ...


@dataclass(frozen=True)
class EvidencePreparationResult:
    mode: DataPreparationMode
    candidates: CandidateEvidenceSet
    pack: EvidencePack
    usages: tuple[ModelUsage, ...]
    usage_complete: bool = True
    retries: int = 0

    @property
    def total_tokens(self) -> int:
        return sum(usage.total_tokens for usage in self.usages)


class EvidencePreparationService:
    def __init__(self, retriever: EvidenceRetriever, data_expert=None):
        self.retriever = retriever
        self.data_expert = data_expert

    def prepare(
        self, mode: DataPreparationMode, report_id: str, request_text: str
    ) -> EvidencePreparationResult:
        candidates = self.retrieve(report_id, request_text)
        return self.prepare_candidates(mode, candidates, request_text)

    def retrieve(self, report_id: str, request_text: str) -> CandidateEvidenceSet:
        candidates = self.retriever.retrieve(report_id, request_text)
        if candidates.report_id != report_id:
            raise ValueError("retriever report identity drift")
        return candidates

    def prepare_candidates(
        self,
        mode: DataPreparationMode,
        candidates: CandidateEvidenceSet,
        request_text: str,
    ) -> EvidencePreparationResult:
        report_id = candidates.report_id
        if mode is DataPreparationMode.PLANNER_DIRECT:
            return EvidencePreparationResult(
                mode, candidates, EvidencePack.for_planner_direct(candidates), ()
            )
        if mode is not DataPreparationMode.EXPERT:
            raise ValueError("unsupported data preparation mode")
        if self.data_expert is None:
            raise ValueError("expert mode requires a Data Expert agent")
        result: AgentResult[EvidenceSelection] = self.data_expert.run({
            "report_id": report_id,
            "request_text": request_text,
            "candidates": candidates.to_dict(),
        })
        selection = result.artifact
        try:
            if selection.report_id != report_id:
                raise ValueError("Data Expert report identity drift")
            if selection.candidate_snapshot_hash != candidates.snapshot_hash:
                raise ValueError("Data Expert candidate snapshot drift")
            allowed_schema = set(candidates.schema_refs)
            allowed_mappings = set(candidates.mapping_refs)
            allowed_skills = set(candidates.skill_refs)
            allowed_evidence = set(
                candidates.schema_refs + candidates.mapping_refs
                + candidates.skill_refs + candidates.probe_refs
            )
            selected_schema_refs = tuple(
                ref for ref in selection.selected_schema_refs if ref in allowed_schema
            )
            selected_mapping_refs = tuple(
                ref for ref in selection.selected_mapping_refs if ref in allowed_mappings
            )
            selected_skill_refs = tuple(
                ref for ref in selection.selected_skill_refs if ref in allowed_skills
            )
            evidence_refs = tuple(
                ref for ref in selection.evidence_refs if ref in allowed_evidence
            )
            discarded = (
                len(selection.selected_schema_refs) - len(selected_schema_refs)
                + len(selection.selected_mapping_refs) - len(selected_mapping_refs)
                + len(selection.selected_skill_refs) - len(selected_skill_refs)
                + len(selection.evidence_refs) - len(evidence_refs)
            )
            unresolved_questions = selection.unresolved_questions
            if discarded:
                unresolved_questions += (
                    f"Data Expert proposed {discarded} references outside the frozen "
                    "candidate set; discarded.",
                )
            index = getattr(self.retriever, 'index', None)
            if index is not None and index.config.get('origin') == 'live-u9-catalog':
                from report_agent.evidence.schema_scope import observation_dependency_closure
                selected_schema_refs = observation_dependency_closure(
                    candidates.schema_refs, selected_schema_refs,
                    index.config.get('runtime_observations'),
                    index.config.get('live_schema_hash'))
            pack = EvidencePack.from_expert(
                candidates,
                selected_schema_refs=selected_schema_refs,
                selected_mapping_refs=selected_mapping_refs,
                selected_skill_refs=selected_skill_refs,
                unresolved_questions=unresolved_questions,
                evidence_refs=evidence_refs,
            )
        except ValueError as exc:
            failure = DeterministicHardFailure(
                "Data Expert output violates frozen evidence",
                usage=result.usage,
            )
            failure.attempts = result.attempts
            failure.retries = result.attempts - 1
            failure.usage_complete = result.usage_complete
            raise failure from exc
        return EvidencePreparationResult(
            mode, candidates, pack, (result.usage,), result.usage_complete,
            result.attempts - 1,
        )

    def retry_budget(self, mode: DataPreparationMode) -> int:
        if mode is DataPreparationMode.PLANNER_DIRECT:
            return 0
        if self.data_expert is None:
            raise ValueError("expert mode requires a Data Expert agent")
        budget = getattr(self.data_expert, "retry_budget", None)
        if budget is None:
            raise ValueError("Data Expert must expose its frozen retry budget")
        return budget


def build_codex_data_expert(
    client, report_id: str, retry_budget: int = 1, *, record_catalog=None,
    private_source=None, runtime_observations=None, static_module_evidence=None,
):
    """Build the bounded Codex stage used only by the Expert preparation arm."""
    from report_agent.agents.codex_stage import CodexStageAgent, RetryingStageAgent
    from report_agent.agents.codecs import EVIDENCE_SELECTION_CODEC
    from report_agent.agents.prompts import DATA_EXPERT_PROMPT

    if runtime_observations:
        from report_agent.execution.shared_validation import validated_supporting_refs
        visible = validated_supporting_refs(runtime_observations, set(record_catalog or {}))
        runtime_observations = {**runtime_observations, 'observations': [
            item for item in runtime_observations.get('observations', ())
            if item.get('observation_id') in visible]}

    source = dict(private_source or {})
    source.pop('static_module_evidence', None)
    module_context = ({'static_module_evidence': static_module_evidence}
                      if static_module_evidence is not None else {})
    agent = CodexStageAgent(
        "data_expert", DATA_EXPERT_PROMPT, EVIDENCE_SELECTION_CODEC, client,
        context={
            "report_id": report_id,
            "candidate_schema_records": list((record_catalog or {}).values()),
            **source,
            **module_context,
            "runtime_observations": runtime_observations,
        },
    )
    return RetryingStageAgent(agent, retry_budget)
