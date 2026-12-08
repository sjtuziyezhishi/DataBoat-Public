"""Read fixed column metadata through an explicitly approved linked route."""
import argparse,json,os,sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from report_agent.connectors.finereport_readonly import FineReportReadonlyTransport
from report_agent.connectors.linked_columns import probe_linked_columns


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--job',type=Path,required=True);p.add_argument('--output',type=Path,required=True)
    a=p.parse_args()
    if a.output.exists():raise ValueError('Choose a new private receipt path')
    job=json.loads(a.job.read_text(encoding='utf-8-sig'))
    path=(a.job.parent/job['transport_config']).resolve()
    config=json.loads(path.read_text(encoding='utf-8-sig'))
    config['credentials_file']=str((path.parent/config['credentials_file']).resolve())
    transport=FineReportReadonlyTransport(config)
    try:
        result=probe_linked_columns(transport,**{k:job[k] for k in ('server','database','tables','approved_routes')},
                                    max_rows=job.get('max_rows',5000),include_storage=job.get('include_storage',False))
    except Exception as e:
        result={'state':'unavailable','complete':False,'error_type':type(e).__name__,
                'diagnostic':getattr(e,'diagnostic',None),'database_modified':False}
    finally:transport.close()
    a.output.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
    with a.output.open('x',encoding='utf8') as f:
        os.chmod(a.output,0o600);json.dump(result,f,ensure_ascii=False,indent=2)
    print(json.dumps({'state':result['state'],'columns':len(result.get('rows',[])),'database_modified':False}))
    return 0 if result['state']=='measured' else 1


if __name__=='__main__':raise SystemExit(main())
