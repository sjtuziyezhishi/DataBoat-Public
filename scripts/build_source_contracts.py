"""Bind measured source metadata to original CPT output names, without SQL execution."""
import argparse,hashlib,json,os,sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from report_agent.migration.source_metadata_contract import derive_source_contracts


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--job',type=Path,required=True)
    p.add_argument('--output',type=Path,required=True);a=p.parse_args()
    job=json.loads(a.job.read_text(encoding='utf-8-sig'))
    raw=(a.job.parent/job['source_cpt']).read_bytes()
    if hashlib.sha256(raw).hexdigest()!=job['source_sha256']:raise ValueError('Source CPT fingerprint mismatch')
    captures={}
    for name,spec in job['datasets'].items():
        captures[name]={k:spec[k] for k in ('connection_name','server','database')}
        captures[name]['receipt']=json.loads((a.job.parent/spec['metadata_file']).read_text(encoding='utf-8-sig'))
    result=derive_source_contracts(raw,captures)
    a.output.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
    with a.output.open('x',encoding='utf8') as f:
        os.chmod(a.output,0o600);json.dump(result,f,ensure_ascii=False,indent=2)
    print(json.dumps({'datasets':len(result),'columns':[len(r['columns']) for r in result],
        'sql_executed':False,'database_modified':False}))


if __name__=='__main__':main()
