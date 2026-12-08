"""Assemble every original CPT query while retaining the original workbook.

This command does not connect to databases or certify migration correctness.
"""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from report_agent.reporting.original_migration import write_original_candidate


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manifest', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    result = write_original_candidate(args.manifest, args.output)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == '__main__':
    main()
