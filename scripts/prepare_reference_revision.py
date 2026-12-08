"""Assemble private source-aligned reference drafts without running SQL."""
import argparse
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from report_agent.evaluation.reference_revision import prepare_reference_revision


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--job', required=True)
    parser.add_argument('--output', required=True)
    args = parser.parse_args()
    result = prepare_reference_revision(args.job, args.output)
    print(f"Assembled {result['case_count']} reference drafts; ready_for_scoring=false; SQL not executed.")


if __name__ == '__main__':
    main()
