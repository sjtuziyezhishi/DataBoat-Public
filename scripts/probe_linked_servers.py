"""Capture fixed routing metadata without expanding business SQL authorization."""
import argparse, json, os, sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from report_agent.connectors.finereport_readonly import FineReportReadonlyTransport
from report_agent.connectors.linked_server_inventory import probe_linked_server_inventory


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--transport-config',type=Path,required=True)
    p.add_argument('--output',type=Path,required=True)
    p.add_argument('--max-rows',type=int,default=50)
    a=p.parse_args()
    if a.output.exists():raise ValueError('Choose a new private metadata receipt path')
    config=json.loads(a.transport_config.read_text(encoding='utf-8-sig'))
    config['credentials_file']=str((a.transport_config.parent/config['credentials_file']).resolve())
    transport=FineReportReadonlyTransport(config)
    try:result=probe_linked_server_inventory(transport,max_rows=a.max_rows)
    except Exception as e:
        result={'state':'unavailable','complete':False,'error_type':type(e).__name__,
                'diagnostic':getattr(e,'diagnostic',None),'database_modified':False}
    finally:transport.close()
    a.output.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
    with a.output.open('x',encoding='utf8') as f:
        os.chmod(a.output,0o600);json.dump(result,f,ensure_ascii=False,indent=2)
    print(json.dumps({'state':result['state'],'rows':len(result.get('rows',[])),
                      'target_access_verified':False,'database_modified':False}))
    raise SystemExit(0 if result['state']=='measured' else 1)
