"""Evaluate supplied frozen report values offline; never generate or query."""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from report_agent.evaluation.requirement_benchmark import evaluate_requirement_cases


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--job',required=True,type=Path)
    parser.add_argument('--output',required=True,type=Path)
    args=parser.parse_args()
    if args.job.resolve()==args.output.resolve():
        parser.error('Output must differ from input job')
    with args.job.open(encoding='utf-8-sig') as stream:
        job=json.load(stream)
    cases=job.get('cases') if isinstance(job,dict) else job
    result=evaluate_requirement_cases(cases)
    # Only the explicitly designated file is written; its parent must exist.
    with args.output.open('w',encoding='utf-8') as stream:
        json.dump(result,stream,ensure_ascii=False,sort_keys=True,indent=2,allow_nan=False)
        stream.write('\n')
    print(json.dumps({'scheduled_cases':result['scheduled_cases'],'evaluation_coverage':result['evaluation_coverage']},ensure_ascii=False))
    return 0


if __name__=='__main__':
    raise SystemExit(main())
