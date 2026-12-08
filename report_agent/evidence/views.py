"""Least-privilege projections of one Evidence Pack for each agent role."""

from __future__ import annotations

from report_agent.evidence.models import EvidencePack


def evidence_view(pack: EvidencePack, role: str) -> dict:
    common = {
        "evidence_pack_ref": f"evidence:{pack.report_id}:{pack.pack_hash}",
        "evidence_pack_hash": pack.pack_hash,
        "candidate_snapshot_hash": pack.candidate_snapshot_hash,
        "preparation_mode": pack.preparation_mode,
    }
    if role == "requirement":
        return {**common, "unresolved_question_count": len(pack.unresolved_questions)}
    if role == "supervisor":
        return {
            **common,
            "candidate_count": len(pack.candidate_schema_refs),
            "selected_count": len(pack.selected_schema_refs),
            "unresolved_question_count": len(pack.unresolved_questions),
        }
    if role == "worker":
        schema_refs = (
            pack.selected_schema_refs
            if pack.preparation_mode == "expert"
            else pack.candidate_schema_refs
        )
        mapping_refs = (
            pack.selected_mapping_refs
            if pack.preparation_mode == "expert"
            else pack.candidate_mapping_refs
        )
        skill_refs = (
            pack.selected_skill_refs
            if pack.preparation_mode == "expert"
            else pack.skill_refs
        )
        return {
            **common,
            "allowed_schema_refs": list(schema_refs),
            "allowed_mapping_refs": list(mapping_refs),
            "skill_refs": list(skill_refs),
            "evidence_refs": list(pack.evidence_refs),
        }
    if role in {"planner", "reviewer", "monolithic", "data_expert"}:
        value = pack.to_dict()
        # Questions remain in the Manager's private preparation record, not the
        # trusted evidence delivered for generation. Agents do not resolve them.
        value.pop('unresolved_questions', None)
        return {key: list(item) if isinstance(item, tuple) else item for key, item in value.items()}
    raise ValueError(f"unsupported evidence role: {role}")
