"""Evaluate CPT outputs; never score SQL string similarity."""
import argparse,json,sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from report_agent.evaluation.result_job import run_job,read,write

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    source=p.add_mutually_exclusive_group(required=True)
    source.add_argument('--job',type=Path);source.add_argument('--suite',type=Path)
    p.add_argument('--output',required=True,type=Path)
    p.add_argument('--execute',action='store_true',help='Invoke the configured trusted read-only CPT result broker')
    p.add_argument('--generate',action='store_true',help='Call the existing generation framework with the fixed task prompt')
    p.add_argument('--allow-model-input',action='store_true',help='Confirm authorization to send this case input to model service')
    a=p.parse_args()
    # This legacy suite evaluates jobs sequentially. It cannot provide the
    # required all-generation-before-any-reference-evaluation barrier.
    if a.suite and a.generate:
        p.error('--suite cannot use --generate; use scripts/run_parallel_catalog_benchmark.py for globally isolated multi-case generation and evaluation')
    options=dict(execute=a.execute,generate=a.generate,allow_model_input=a.allow_model_input)
    if a.suite:
        jobs=read(a.suite)
        if not isinstance(jobs,list) or not jobs or len(jobs)!=len(set(jobs)):p.error('Suite must contain unique job paths')
        a.output.mkdir(parents=True,exist_ok=False)
        records=[run_job((a.suite.parent/name).resolve(),a.output/('case-'+str(i)),**options) for i,name in enumerate(jobs,1)]
        # Full-suite success denominator includes ALL scheduled cases, never just successes.
        completed=[r for r in records if r['score'] is not None]
        result={'cases':records,'scheduled_cases':len(records),'scored_cases':len(completed),
                'evaluation_coverage':len(completed)/len(records),
                'full_suite_pass_rate':sum(r['state']=='passed' for r in records)/len(records),
                'mean_data_score':sum(r['score'] for r in records)/len(records) if len(completed)==len(records) else None,
                'human_approved':False}
        field_scored=[r for r in records if r.get('field_accuracy') is not None]
        result.update(field_scored_cases=len(field_scored),field_evaluation_coverage=len(field_scored)/len(records),
                      mean_field_accuracy=sum(r['field_accuracy'] for r in field_scored)/len(records) if len(field_scored)==len(records) else None,
                      mean_observed_field_accuracy=sum(r['field_accuracy'] for r in field_scored)/len(field_scored) if field_scored else None)
        primary=[r['primary_score'] for r in records if r.get('primary_score') is not None]
        result.update(primary_metric='value_overlap_accuracy', primary_scored_cases=len(primary),
                      primary_evaluation_coverage=len(primary)/len(records),
                      mean_primary_score=sum(primary)/len(records) if len(primary)==len(records) else None)
        write(a.output/'summary.json',result)
    else:result=run_job(a.job,a.output,**options)
    print(json.dumps(result,ensure_ascii=False))
    if (a.suite and result['full_suite_pass_rate']!=1) or (not a.suite and result['state']!='passed'):raise SystemExit(1)
