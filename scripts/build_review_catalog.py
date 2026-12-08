"""Freeze a physical-only review catalog from a separately collected private snapshot."""
import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from report_agent.review.catalog import build_review_catalog


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args(argv)
    private = (ROOT / "data" / "enterprise-local").resolve()
    for path in (args.snapshot, args.output):
        try:
            path.resolve().relative_to(private)
        except ValueError:
            parser.error("snapshot and catalog must remain in data/enterprise-local")
    if args.snapshot.resolve() == args.output.resolve():
        parser.error("do not overwrite the original schema snapshot")
    catalog = build_review_catalog(json.loads(args.snapshot.read_text(encoding="utf-8")))
    with args.output.open("x", encoding="utf-8") as output:
        json.dump(catalog, output, ensure_ascii=False, indent=2)
        output.write("\n")
    print(json.dumps({"review_catalog_hash": catalog["catalog_hash"],
                      "physical_records": len(catalog["records"]),
                      "database_accessed": False, "model_called": False}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
