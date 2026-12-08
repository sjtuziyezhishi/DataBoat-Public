"""Prepare or run a frozen synthetic real-model semantic planning comparison."""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from core.experiments.semantic_suite import prepare_suite, run_suite


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--job',required=True)
    group=parser.add_mutually_exclusive_group(required=True)
    group.add_argument('--prepare',action='store_true')
    group.add_argument('--live',action='store_true')
    parser.add_argument('--case-limit',type=int)
    args=parser.parse_args()
    if args.prepare and args.case_limit is not None:parser.error('Prepare freezes all five cases; case-limit is only a run budget')
    result=prepare_suite(args.job) if args.prepare else run_suite(args.job,live=True,case_limit=args.case_limit)
    visible={key:result[key] for key in ('binding_sha256','synthetic_inputs')}
    visible.update({key:result[key] for key in ('completed_trials','scheduled_trials','comparison_complete','usage','arms') if key in result})
    print(json.dumps(visible,ensure_ascii=False))


if __name__=='__main__':main()
