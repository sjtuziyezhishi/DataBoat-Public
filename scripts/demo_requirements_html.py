"""Run the explicitly synthetic SQL-to-HTML demonstration; no company access."""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from report_agent.requirements.demo import build_demo


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',required=True,type=Path)
    parser.add_argument('--approve-demo',action='store_true',help='Insert SYSTEM_TEST synthetic role answers only')
    args=parser.parse_args()
    print(json.dumps(build_demo(args.output,approve=args.approve_demo),ensure_ascii=False))
