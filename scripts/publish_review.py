"""Build, verify and stage a review site on the target server from a private job."""
import argparse
import json
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from report_agent.review.publisher import publish


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--job', type=Path, required=True)
    parser.add_argument('--start', action='store_true', help='Start this new deployment in the background (Linux only)')
    args = parser.parse_args()
    if args.start and not sys.platform.startswith('linux'):
        parser.error('--start requires Linux; omit it for offline publishing')
    result = publish(args.job)
    if args.start:
        from report_agent.review.service import start
        result['runtime'] = start(Path(result['runtime_config']).parent.parent/'deployment.json')
        result['service_started'] = result['runtime']['ready']
    print(json.dumps(result, ensure_ascii=False))


if __name__ == '__main__':
    main()
