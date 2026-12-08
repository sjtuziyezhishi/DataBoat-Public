"""Generate a versioned HTML report from confirmed business requirements."""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from core.framework import run_html as run_job


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--job',required=True,type=Path)
    parser.add_argument('--stage',choices=['prepare','generate','render','all'],default='all')
    parser.add_argument('--live',action='store_true',help='Allow actual configured model and read-only database calls')
    args=parser.parse_args()
    print(json.dumps(run_job(args.job,stage=args.stage,live=args.live),ensure_ascii=False))


if __name__=='__main__':
    main()
