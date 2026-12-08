"""Two-gate workflow for an independently verified report candidate.

This module deliberately does not expose an automatic completion operation.  A
matching, explicit human decision is the only transition to ``completed``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

from report_agent.domain.validation import require_text

from .models import ReviewPackage
from .reconcile import execution_receipts_complete, review_gate


class ReviewWorkflowError(RuntimeError):
    pass


class ReviewPackageStore(Protocol):
    def record_review_package(self, report_id: str, package_hash: str, payload: dict) -> None: ...
    def latest_review_package_hash(self, report_id: str) -> str | None: ...
    def record_review_package_decision(
        self, *, report_id: str, package_hash: str, decision: str,
        reviewer_id: str, comment: str = "",
    ) -> int: ...


@dataclass
class ReviewWorkflow:
    report_id: str
    store: ReviewPackageStore | None = None
    state: str = field(default="generated", init=False)
    active_package_hash: str = field(default="", init=False)

    def __post_init__(self) -> None:
        require_text(self.report_id, "report_id")

    def _require(self, expected: str) -> None:
        if self.state != expected:
            raise ReviewWorkflowError(
                f"expected state {expected!r}, found {self.state!r}"
            )

    def mark_structurally_valid(self) -> None:
        self._require("generated")
        self.state = "structurally_valid"

    def mark_candidate_executed(self) -> None:
        self._require("structurally_valid")
        self.state = "candidate_executed"

    def submit_review_package(
        self, package: ReviewPackage, *, review_agent_verdict: str
    ) -> None:
        if self.state not in {
            "candidate_executed", "independently_reviewed", "awaiting_human", "completed"
        }:
            raise ReviewWorkflowError("candidate must be executed before independent review")
        if package.report_id != self.report_id:
            raise ReviewWorkflowError("review package belongs to another report")
        if review_agent_verdict not in {"pass", "fail", "inconclusive"}:
            raise ReviewWorkflowError("invalid Review Agent verdict")
        if self.store is not None:
            try:
                self.store.record_review_package(
                    self.report_id, package.package_hash, package.to_dict()
                )
            except Exception as exc:
                raise ReviewWorkflowError(f"could not persist immutable package: {exc}") from exc
        self.active_package_hash = package.package_hash
        self.state = "independently_reviewed"
        if (
            execution_receipts_complete(package)
            and review_gate(package.checks) == "pass"
            and review_agent_verdict == "pass"
        ):
            self.state = "awaiting_human"

    def record_human_decision(
        self,
        *,
        package_hash: str,
        decision: str,
        reviewer_id: str,
        comment: str = "",
    ) -> None:
        self._require("awaiting_human")
        require_text(reviewer_id, "reviewer_id")
        if package_hash != self.active_package_hash:
            raise ReviewWorkflowError("human decision targets a stale package hash")
        if decision not in {"approved", "rejected", "needs_changes"}:
            raise ReviewWorkflowError("invalid human decision")
        if self.store is not None:
            try:
                self.store.record_review_package_decision(
                    report_id=self.report_id,
                    package_hash=package_hash,
                    decision=decision,
                    reviewer_id=reviewer_id,
                    comment=comment,
                )
            except Exception as exc:
                raise ReviewWorkflowError(f"could not persist human decision: {exc}") from exc
        self.state = "completed" if decision == "approved" else "independently_reviewed"
