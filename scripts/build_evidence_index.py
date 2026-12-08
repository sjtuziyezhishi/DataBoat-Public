"""Build a sanitized local evidence index without model or database access."""

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from report_agent.evidence.index import NormalizedEvidenceIndex
from report_agent.evidence.u8_schema import read_u8_export
from report_agent.evidence.u9_dictionary import read_u9_dictionary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--u9-json", required=True, type=Path)
    parser.add_argument("--u8-export-dir", type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--allow-external-output", action="store_true")
    parser.add_argument("--allow-incomplete-u8", action="store_true")
    args = parser.parse_args()
    output = args.output.resolve()
    private_root = (ROOT / "data" / "enterprise-local").resolve()
    if not args.allow_external_output and private_root not in output.parents:
        parser.error("output must be inside data/enterprise-local")
    u9 = read_u9_dictionary(args.u9_json)
    records = list(u9.records)
    hashes = {"u9": u9.source_hash}
    u8_complete = False
    warnings = []
    if args.u8_export_dir:
        u8 = read_u8_export(args.u8_export_dir)
        if not u8.coverage_complete and not args.allow_incomplete_u8:
            parser.error("U8 export is incomplete; pass --allow-incomplete-u8 explicitly")
        records.extend(u8.records)
        hashes["u8"] = u8.source_hash
        u8_complete = u8.coverage_complete
        warnings.extend(u8.warnings)
    index = NormalizedEvidenceIndex(
        1, tuple(records), hashes,
        {"neighbor_hops": 1, "u8_coverage_complete": u8_complete},
    )
    output.parent.mkdir(parents=True, exist_ok=True)
    index.save(output)
    print(json.dumps({
        "index_hash": index.index_hash, "record_count": len(index.records),
        "u8_coverage_complete": u8_complete, "warning_count": len(warnings),
        "codex_invoked": False, "database_accessed": False,
    }, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
