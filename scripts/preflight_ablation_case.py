"""Freeze a real retrieval case and enumerate its six ablation cells."""

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from report_agent.evaluation.cases import ExperimentControls
from report_agent.evidence.clues import build_report_clues
from report_agent.evidence.index import NormalizedEvidenceIndex
from report_agent.evidence.preparation import DataPreparationMode
from report_agent.evidence.retriever import EnterpriseEvidenceRetriever
from report_agent.orchestration.variants import ArchitectureVariant


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--index", required=True, type=Path)
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--request", required=True)
    parser.add_argument("--budget", required=True, type=int)
    parser.add_argument("--model", required=True)
    parser.add_argument("--retry-budget", required=True, type=int)
    parser.add_argument("--execution-budget", required=True, type=int)
    args = parser.parse_args()
    index = NormalizedEvidenceIndex.load(args.index)
    clues = build_report_clues(args.manifest, args.request)
    candidates = EnterpriseEvidenceRetriever(
        index, {clues.report_id: args.manifest}, retrieval_budget=args.budget
    ).retrieve(clues.report_id, args.request)
    controls = ExperimentControls(
        args.model, candidates.schema_hash, candidates.snapshot_hash,
        args.retry_budget, args.execution_budget,
    )
    cells = [
        {
            "cell_id": f"{clues.report_id}:{mode.value}:{architecture.value}",
            "preparation_mode": mode.value,
            "architecture": architecture.value,
            "candidate_snapshot_hash": candidates.snapshot_hash,
            "controls_fingerprint": controls.fingerprint(),
        }
        for mode in (DataPreparationMode.EXPERT, DataPreparationMode.PLANNER_DIRECT)
        for architecture in ArchitectureVariant
    ]
    print(json.dumps({
        "report_id": clues.report_id,
        "candidate_snapshot_hash": candidates.snapshot_hash,
        "controls_fingerprint": controls.fingerprint(),
        "cells": cells,
        "codex_invoked": False,
        "database_accessed": False,
    }, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
