"""Capture original CPT static output names through closed read-only metadata."""
import argparse,hashlib,json,os,sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from report_agent.migration.source_contract_capture import capture_source_contracts


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--job',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True,help='NEW private directory, never an existing run')
    args=parser.parse_args();raw=args.job.read_bytes();job=json.loads(raw.decode('utf-8-sig'))
    args.output.mkdir(parents=True,exist_ok=False,mode=0o700)
    def write(name,value):
        with (args.output/name).open('x',encoding='utf-8') as stream:
            os.chmod(args.output/name,0o600);json.dump(value,stream,ensure_ascii=False,indent=2)
    write('job-receipt.json',{'job_sha256':hashlib.sha256(raw).hexdigest(),'job_file':str(args.job.resolve()),
        'implementation_sha256':hashlib.sha256(Path(sys.modules[capture_source_contracts.__module__].__file__).read_bytes()).hexdigest(),
        'implementation_files':{str(p.relative_to(Path(__file__).resolve().parents[1])):hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted((Path(__file__).resolve().parents[1]/'report_agent').rglob('*.py'))},
        'sql_executed_from_cpt':False,'business_rows_read':0,'database_modified':False})
    attempts=[]
    def record(event):
        attempts.append(event);write('attempt-'+str(len(attempts)).zfill(3)+'.json',event)
    try:result=capture_source_contracts(job,args.job.resolve().parent,record_attempt=record)
    except Exception as error:
        # A connector exception can contain connection details. Never serialize
        # arbitrary exception messages, SQL driver strings or credential objects.
        write('failure.json',{'state':'source_metadata_capture_failed','error_type':type(error).__name__,
            'attempts_retained':len(attempts),'contracts_verified':False,'business_rows_read':0,'database_modified':False})
        print(json.dumps({'state':'source_metadata_capture_failed','error_type':type(error).__name__}));return 1
    write('capture.json',result);write('contracts.json',result['contracts'])
    print(json.dumps({'state':result['state'],'datasets':len(result['contracts']),
        'columns':[len(c['columns']) for c in result['contracts']],'business_rows_read':0,'database_modified':False}));return 0


if __name__=='__main__':raise SystemExit(main())
