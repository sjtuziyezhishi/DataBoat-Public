"""Compose pinned formal generation batches into a new private CPT; zero calls."""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from report_agent.migration.combine_generation import combine_generation_batches


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manifest', required=True, type=Path)
    args = parser.parse_args()
    print(json.dumps(combine_generation_batches(args.manifest), ensure_ascii=False))
