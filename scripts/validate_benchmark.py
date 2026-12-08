"""Audit pinned benchmark scope, normal baseline, reference sensitivity and scenario coverage."""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from report_agent.evaluation.benchmark_validity_job import validate_benchmark_job


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--job',required=True);parser.add_argument('--output',required=True)
    args=parser.parse_args();r=validate_benchmark_job(args.job,args.output)
    print(json.dumps({k:r[k] for k in ['technical_ready','ready_for_claimed_business_accuracy',
        'case_count','family_count','ready_case_ids','model_calls','database_calls']}))
    if not r['technical_ready']:raise SystemExit(2)
