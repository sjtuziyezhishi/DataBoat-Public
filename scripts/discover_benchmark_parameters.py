"""Discover private parameter tuples; validate original reference, never score."""
import argparse,json,sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from report_agent.evaluation.parameter_scenarios import discover_parameter_scenarios
from report_agent.connectors.routed_runtime import publish_runtime


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config',type=Path,required=True)
    parser.add_argument('--request',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--max-candidates',type=int,default=20)
    parser.add_argument('--max-trials',type=int,default=3)
    args=parser.parse_args()
    if args.output.exists():raise ValueError('Choose a new private receipt path')
    result=discover_parameter_scenarios(json.loads(args.request.read_text(encoding='utf-8-sig')),
        json.loads(args.config.read_text(encoding='utf-8-sig')),
        max_candidates=args.max_candidates,max_trials=args.max_trials)
    publish_runtime(args.output,result)
    print(json.dumps({'state':result['state'],'candidate_tuples':len(result['tuples']),
                      'original_query_trials':len(result['trials']),'database_modified':False,'score':None}))
    return 0 if result['state']=='selected' else 1


if __name__=='__main__':raise SystemExit(main())
