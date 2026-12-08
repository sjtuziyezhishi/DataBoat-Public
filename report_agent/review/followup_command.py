"""One reproducible build command for an already repaired follow-up candidate.

Does not generate SQL, execute database queries, deploy or approve reports.
"""
from pathlib import Path
from .iteration import prepare_iteration


def build_followup(config, output, iteration, parent_sha256, resolution, archive,
                   *, feedback_refs=(), model_settings=None):
    if iteration < 2:
        raise ValueError("Follow-up command requires round 2 or later")
    if not feedback_refs:
        raise ValueError("Follow-up requires original feedback references")
    output = Path(output)
    print("CHECK_FEEDBACK_AND_BUILD", flush=True)
    receipt = prepare_iteration(
        Path(config), output, iteration, parent_sha256=parent_sha256,
        feedback_refs=list(feedback_refs), model_settings=model_settings,
        feedback_resolution=Path(resolution), feedback_archive=Path(archive))
    return {"iteration": receipt, "archive": str(output / "review-site.tar.gz"),
            "human_approved": False, "database_queries_executed": False, "deployed": False}
