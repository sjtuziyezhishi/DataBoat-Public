"""Start or check an already published review deployment (Linux process control)."""
import argparse
import json
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from report_agent.review.service import start,status


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=['start','status'])
    parser.add_argument('--deployment',type=Path,required=True)
    args=parser.parse_args()
    result=(start if args.action=='start' else status)(args.deployment)
    print(json.dumps(result,ensure_ascii=False))
    if not result['ready']:return 1
    return 0


if __name__=='__main__':
    raise SystemExit(main())
