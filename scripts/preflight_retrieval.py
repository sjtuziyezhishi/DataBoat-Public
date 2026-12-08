"""Run sanitized evidence retrieval only; never invoke Codex or a database."""

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from report_agent.evidence.clues import build_report_clues
from report_agent.evidence.index import NormalizedEvidenceIndex
from report_agent.evidence.retriever import EnterpriseEvidenceRetriever


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--index", required=True, type=Path)
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--request", required=True)
    parser.add_argument("--budget", required=True, type=int)
    args = parser.parse_args()
    index = NormalizedEvidenceIndex.load(args.index)
    clues = build_report_clues(args.manifest, args.request)
    candidates = EnterpriseEvidenceRetriever(
        index, {clues.report_id: args.manifest}, retrieval_budget=args.budget
    ).retrieve(clues.report_id, args.request)
    print(json.dumps({
        "report_id": clues.report_id,
        "index_hash": index.index_hash,
        "candidate_snapshot_hash": candidates.snapshot_hash,
        "schema_hash": candidates.schema_hash,
        "corpus_hash": candidates.corpus_hash,
        "schema_ref_count": len(candidates.schema_refs),
        "schema_refs": list(candidates.schema_refs),
        "u8_coverage_complete": bool(index.config.get("u8_coverage_complete", False)),
        "codex_invoked": False,
        "database_accessed": False,
    }, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
