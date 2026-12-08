"""Measure E5 governance/recovery invariants with synthetic local databases only."""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.experiments.semantic_invariants import run_semantic_invariants


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True, help='New synthetic evidence directory; existing paths are rejected')
    args = parser.parse_args(argv)
    result = run_semantic_invariants(args.output)
    print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
    return 0 if result['status'] == 'passed' else 1


if __name__ == '__main__':
    raise SystemExit(main())
