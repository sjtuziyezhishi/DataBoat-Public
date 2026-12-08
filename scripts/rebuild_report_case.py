"""Reassemble saved SQL and original CPT from a fingerprinted private case."""
import argparse
import json
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from report_agent.reporting.case_rebuild import rebuild_case

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manifest',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args()
    print(json.dumps(rebuild_case(args.manifest,args.output),ensure_ascii=False))

if __name__=='__main__':main()
