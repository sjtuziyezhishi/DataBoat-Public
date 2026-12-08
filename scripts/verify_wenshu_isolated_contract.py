"""Prepare by default. --run opts into only an isolated invalid-subject probe."""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from integrations.wenshu_bridge.isolated_probe import verify


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('duplicate JSON job key')
        result[key] = value
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--job', type=Path, required=True)
    parser.add_argument('--run', action='store_true')
    parser.add_argument('--smoke', action='store_true', help='with --run, run only /bin/true in the sandbox')
    args = parser.parse_args()
    try:
        if args.job.stat().st_size > 256 * 1024:
            raise ValueError('job exceeds 256 KiB')
        data = json.loads(args.job.read_text(encoding='utf-8-sig'), object_pairs_hook=unique_object)
        result = verify(data, run=args.run, smoke=args.smoke)
    except (ValueError, OSError, SyntaxError):
        print(json.dumps(dict(status='invalid_job', details_suppressed=True)))
        return 2
    print(json.dumps(result))
    return 0 if result['status'] in {'prepared', 'sandbox_smoke_passed', 'authentication_rejection_passed'} else 1


if __name__ == '__main__':
    raise SystemExit(main())
