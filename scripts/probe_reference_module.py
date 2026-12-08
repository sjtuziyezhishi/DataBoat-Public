"""Capture one evaluator-only module definition into a new private receipt."""
import argparse,json,sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from report_agent.connectors.finereport_readonly import FineReportReadonlyTransport
from report_agent.connectors.module_metadata import probe_module_definition
from report_agent.connectors.routed_runtime import publish_runtime


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--transport-config',type=Path,required=True)
    parser.add_argument('--schema',required=True);parser.add_argument('--name',required=True)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--max-bytes',type=int,default=256*1024)
    args=parser.parse_args()
    if args.output.exists():raise ValueError('Choose a new private receipt path')
    config=json.loads(args.transport_config.read_text(encoding='utf-8-sig'))
    config['credentials_file']=str((args.transport_config.parent/config['credentials_file']).resolve())
    transport=FineReportReadonlyTransport(config)
    try:
        try:result=probe_module_definition(transport,database=config['database'],schema=args.schema,
            name=args.name,max_bytes=args.max_bytes)
        except Exception as error:
            result={'state':'unavailable','error_type':type(error).__name__,
                'diagnostic':getattr(error,'diagnostic',None),'database_modified':False,'definition_executed':False}
    finally:transport.close()
    publish_runtime(args.output,result)
    print(json.dumps({k:result.get(k) for k in ['state','reason','definition_bytes','database_modified','definition_executed']}))
    return 0 if result['state']=='measured' else 1


if __name__=='__main__':raise SystemExit(main())
