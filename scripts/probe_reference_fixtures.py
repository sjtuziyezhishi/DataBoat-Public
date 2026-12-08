"""Run pinned evaluator-only source fixture observations through read-only gates."""
import argparse
import json
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from report_agent.evaluation.reference_fixture_probe import probe_reference_fixtures


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--job',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args()
    result=probe_reference_fixtures(args.job,args.output)
    print(json.dumps({'state':result['state'],'query_count':len(result['queries']),
                      'database_modified':False,'comparison_authorized':False,'score':None}))
    return 0


if __name__=='__main__':raise SystemExit(main())
