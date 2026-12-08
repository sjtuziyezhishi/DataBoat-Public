"""Supported production entry for the dedicated single-model C branch.

Historical architecture types remain readable by archived experiment tooling.
New formal generation uses this factory and cannot select A or B.
"""
from report_agent.orchestration.variants import ArchitectureVariant
from report_agent.orchestration.codex_factory import CodexVariantFactory


def require_single_model(variant="monolithic_c"):
    if variant != ArchitectureVariant.MONOLITHIC_C:
        raise ValueError("This branch supports only monolithic_c; use the benchmark release for historical A/B experiments")
    return ArchitectureVariant.MONOLITHIC_C


class SingleModelFactory(CodexVariantFactory):
    def build(self, variant=ArchitectureVariant.MONOLITHIC_C, *, initial_spec=None):
        return super().build(require_single_model(variant), initial_spec=initial_spec)
