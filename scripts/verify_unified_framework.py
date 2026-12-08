"""Run three synthetic local application paths with one private knowledge DB."""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.demo import verify_unified_framework


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True, help='Fresh empty private synthetic evidence directory')
    parser.add_argument('--revoke-shared', action='store_true', help='Revoke the fixture rule before running three new tasks')
    args = parser.parse_args(argv)
    result = verify_unified_framework(args.output, revoke_shared=args.revoke_shared)
    print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
