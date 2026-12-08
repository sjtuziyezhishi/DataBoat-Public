from dataclasses import replace

from report_agent.domain.artifacts import HumanDecision

from .models import FamilyPolicy


class PolicyCompiler:
    def propose_family(self, family_id: str, source_policy_ids: tuple[str, ...], parameter_schema: dict[str, str]) -> FamilyPolicy:
        if len(source_policy_ids) < 2: raise ValueError("family proposal requires multiple exact policies")
        return FamilyPolicy(family_id, tuple(source_policy_ids), dict(parameter_schema))

    def activate_family(self, proposal: FamilyPolicy, decision: HumanDecision | None) -> FamilyPolicy:
        if decision is None or decision.decision != "approved" or decision.report_id != proposal.family_id:
            raise ValueError("family activation requires a distinct approval")
        return replace(proposal, status="active", reviewer_id=decision.reviewer_id)
