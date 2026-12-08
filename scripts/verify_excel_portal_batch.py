"""Run private Excel delivery jobs sequentially and retain every failure receipt.

Input JSON: jobs (list of job JSON paths), receipt (private batch JSON path).
No enterprise artifacts belong in Git. --live explicitly creates test tasks.
"""
import argparse
import importlib.util
import json
import time
from pathlib import Path


def run_batch(config,run_one):
    paths=config['jobs'];target=Path(config['receipt'])
    if not isinstance(paths,list) or not 1<=len(paths)<=50:raise ValueError('One to50 bounded jobs required')
    if target.exists():raise ValueError('Batch receipt exists; use a new attempt directory')
    target.parent.mkdir(parents=True,exist_ok=True)
    result={'state':'running','business_approved':False,'cases':[]}
    def save():target.write_text(json.dumps(result,ensure_ascii=True,indent=2),encoding='utf8')
    save()
    for path in paths:
        job=json.loads(Path(path).read_text(encoding='utf-8-sig'))
        entry={'run_id':job['run_id'],'state':'running','started_at':time.time()};result['cases'].append(entry);save()
        try:
            expected=job.get('expected_retrieval','all_columns')
            accepted={'all_columns':'real_data_verified','partial_columns':'partial_data_verified'}
            if expected not in accepted:raise ValueError('Batch scoring requires an explicit retrieval expectation')
            receipt=run_one(job)
            if receipt.get('acceptance')!=accepted[expected] or not receipt.get('retrieval'):
                raise ValueError('Execution snapshot does not match the expected retrieval coverage')
            entry.update(state='passed',task_id=receipt['task_id'],expected_retrieval=expected,
                         retrieval=receipt['retrieval'],html_url=receipt.get('html_url'))
        except Exception as exc:
            entry.update(state='failed',error_type=type(exc).__name__)
            private=Path(job['receipt'])
            if private.exists():entry['attempt_receipt']=str(private)
        entry['finished_at']=time.time();save()
    result['passed']=sum(c['state']=='passed' for c in result['cases'])
    for mode in ('all_columns','partial_columns'):
        result[mode+'_passed']=sum(c['state']=='passed' and c.get('expected_retrieval')==mode for c in result['cases'])
    result['state']='passed' if result['passed']==len(paths) else 'incomplete';save()
    return result


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--job',required=True);parser.add_argument('--live',action='store_true');args=parser.parse_args()
    if not args.live:parser.error('--live required for real API/model/database validation')
    source=Path(__file__).with_name('verify_excel_portal_delivery.py')
    spec=importlib.util.spec_from_file_location('excel_delivery_verifier',source);module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    result=run_batch(json.loads(Path(args.job).read_text(encoding='utf-8-sig')),module.run)
    raise SystemExit(0 if result['state']=='passed' else 1)
