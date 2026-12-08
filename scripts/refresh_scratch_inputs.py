"""Capture fresh bounded private evaluator inputs; no programmes or scores."""
import argparse
import json
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from report_agent.evaluation.scratch_refresh import refresh_scratch_inputs


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--job',type=Path,required=True);p.add_argument('--output',type=Path,required=True)
    a=p.parse_args();job=json.loads(a.job.read_text(encoding='utf-8-sig'))
    result=refresh_scratch_inputs((a.job.parent/job['recipe_file']).absolute(),job['recipe_sha256'],a.output,
                                 parameters=job['parameters'],source_binding=job['source_binding'])
    print(json.dumps({'state':result['state'],'snapshots':len(result['snapshots']),
        'rows':sum(s['row_count'] for s in result['snapshots']),'comparison_authorized':False,'database_modified':False}))


if __name__=='__main__':main()
