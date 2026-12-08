"""Rehearse first/second/third review with synthetic files and isolated HTTP/SQLite."""
import argparse,json,sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from report_agent.review.lifecycle_check import verify_lifecycle

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',required=True,type=Path,help='New private output directory; never a live case directory')
    args=parser.parse_args()
    print(json.dumps(verify_lifecycle(args.output),ensure_ascii=False))
