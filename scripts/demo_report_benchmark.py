"""Exercise the executor protocol with synthetic CPTs; no database/model calls."""
import argparse,json,sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from report_agent.evaluation.result_job import run_job,write

if __name__=='__main__':
 p=argparse.ArgumentParser(description=__doc__);p.add_argument('--output',required=True,type=Path);a=p.parse_args()
 a.output.mkdir(parents=True,exist_ok=False)
 for name,sql in [('reference','SELECT 1 AS n'),('candidate','WITH x AS (SELECT 1 AS n) SELECT n FROM x')]:
  (a.output/(name+'.cpt')).write_text('<WorkBook><TableDataMap><TableData name="ds1"><Query>'+sql+'</Query></TableData></TableDataMap></WorkBook>')
 job={'case_id':'synthetic-equivalent-sql','candidate_cpt':'candidate.cpt','reference_cpt':'reference.cpt',
      'executor_command':[sys.executable,str(Path(__file__).resolve().parents[1]/'examples/benchmark/demo_executor.py')],
      'context':{'target_id':'SYNTHETIC_ONLY','data_version':'fixture-1','parameters':{}},'views':[{'id':'detail'}],'max_rows':10}
 write(a.output/'job.json',job);result=run_job(a.output/'job.json',a.output/'scored',execute=True)
 print(json.dumps({'synthetic_only':True,'database_called':False,'result':result}))
 if result['score']!=100:raise SystemExit(1)
