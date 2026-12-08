"""Register a FineReport migration case without persisting enterprise SQL."""

import argparse
import hashlib
import json
from pathlib import Path
import sys
from typing import Any

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
if str(REPOSITORY_ROOT) not in sys.path:
    sys.path.insert(0, str(REPOSITORY_ROOT))

from report_agent.domain.validation import require_text
from report_agent.ingestion.cpt import parse_cpt


def _dataset_manifest(dataset) -> dict[str, Any]:
    payload = {
        "name": dataset.name,
        "kind": dataset.kind,
        "parameters": list(dataset.parameters),
        "table_refs": list(dataset.table_refs),
    }
    if dataset.kind == "sql":
        payload["query_sha256"] = hashlib.sha256(dataset.query.encode("utf-8")).hexdigest()
    return payload


def register_report(
    source_path: str | Path,
    report_id: str,
    target_system: str,
    protected_source_ref: str,
    output_path: str | Path,
) -> dict[str, Any]:
    require_text(report_id, "report_id")
    require_text(target_system, "target_system")
    require_text(protected_source_ref, "protected_source_ref")
    report = parse_cpt(source_path)
    manifest = {
        "manifest_version": 1,
        "report_id": report_id,
        "source_mode": "migration",
        "target_system": target_system,
        "protected_source_ref": protected_source_ref,
        "source_name": report.source_name,
        "source_sha256": report.sha256,
        "source_byte_size": report.byte_size,
        "dataset_count": report.dataset_count,
        "sql_query_count": report.sql_query_count,
        "datasets": [_dataset_manifest(dataset) for dataset in report.datasets],
        "warnings": list(report.warnings),
    }
    destination = Path(output_path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--report-id", required=True)
    parser.add_argument("--target-system", default="U9")
    parser.add_argument("--protected-source-ref", required=True)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    manifest = register_report(
        args.source,
        args.report_id,
        args.target_system,
        args.protected_source_ref,
        args.output,
    )
    print(
        json.dumps(
            {
                "report_id": manifest["report_id"],
                "dataset_count": manifest["dataset_count"],
                "sql_query_count": manifest["sql_query_count"],
                "output": str(args.output),
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
