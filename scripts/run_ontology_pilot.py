"""Offline fixture or authenticated upstream readback; never access U8/U9."""
import argparse
from datetime import datetime,timezone
import hashlib,json,os,sys
import subprocess
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:sys.path.insert(0,str(ROOT))
from report_agent.ontology.synthetic import create_fixture,evaluate_fixture
from report_agent.ontology.client import OntologyClient


def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('mode',choices=('offline','upstream-contract','live-readback'))
    p.add_argument('--output',type=Path,required=True)
    p.add_argument('--database-id',action='append',default=[])
    p.add_argument('--upstream',type=Path)
    args=p.parse_args(argv)
    private=(ROOT/'data/enterprise-local').resolve()
    out=args.output.resolve()
    if not out.is_relative_to(private):p.error('output must be in ignored data/enterprise-local')
    if out.exists():p.error('refuse to overwrite output directory')
    out.mkdir(parents=True)
    receipt={'mode':args.mode,'checked_at':datetime.now(timezone.utc).isoformat(),
             'enterprise_database_accessed':False,'enterprise_database_modified':False,
             'upstream_end_to_end_passed':False}
    if args.mode=='offline':
        source=create_fixture(out/'receivables.sqlite')
        receipt.update(status='offline_fixture_only',fixture=evaluate_fixture(source),
                       source_sha256=hashlib.sha256(source.read_bytes()).hexdigest())
    elif args.mode=='upstream-contract':
        if not args.upstream:p.error('--upstream is required for genuine schema-contract check')
        revision=subprocess.check_output(['git','-C',str(args.upstream),'rev-parse','HEAD'],text=True).strip()
        pin=json.loads((ROOT/'deploy/auto-ontology/upstream.json').read_text())
        if revision!=pin['revision']:raise ValueError('upstream revision mismatch')
        schema_file=args.upstream/'auto_ontology/server/model_interchange/schemas.py'
        sys.path.insert(0,str(args.upstream.resolve()))
        from auto_ontology.server.model_interchange.schemas import AutoOntologyModelDocument
        document={'data_layer':{'databases':[{'id':'synthetic-db','dialect':'sqlite','schemas':[{
            'id':'main-schema','name':'main','database_name':'receivables',
            'tables':[{'id':'receivable-table','name':'receivables','pk':['receivable-id'],
             'columns':[{'id':'receivable-id','name':'id','type':'TEXT','is_unique':True},
                        {'id':'balance','name':'balance_cents','type':'INTEGER'}]}]}]}]},
            'semantic_layer':{'terms':[{'id':'receivable-term','name':'Receivable',
             'represents':['receivable-table'],'columns_attributes':[{'id':'balance-attr','name':'Balance','column_id':'balance'}]}]}}
        parsed=AutoOntologyModelDocument.model_validate(document)
        roundtrip=AutoOntologyModelDocument.model_validate_json(parsed.model_dump_json())
        if parsed!=roundtrip:raise ValueError('native contract roundtrip mismatch')
        (out/'synthetic-native-document.json').write_text(parsed.model_dump_json(indent=2),encoding='utf-8')
        receipt.update(status='genuine_upstream_schema_contract_only',upstream_revision=revision,
            upstream_schema_sha256=hashlib.sha256(schema_file.read_bytes()).hexdigest(),
            upstream_schema_exercised=True,upstream_runtime_exercised=False,
            missing_gates=['service deployment','real model compilation','query validation','M1 bridge'])
    else:
        try:
            if not args.database_id:raise ValueError('explicit synthetic database scope required')
            client=OntologyClient(os.environ.get('AUTO_ONTOLOGY_ORIGIN','http://127.0.0.1:18400'),
                                  os.environ.get('AUTO_ONTOLOGY_API_TOKEN',''))
            ready=client.readiness()
            if ready.get('calculated') is not True:raise ValueError('upstream ontology is not calculated')
            raw=client.export_native(args.database_id)
            import yaml
            document=yaml.safe_load(raw)
            databases=document.get('data_layer',{}).get('databases',[])
            if {d.get('id') for d in databases}!=set(args.database_id):raise ValueError('native export scope mismatch')
            if any(d.get('dialect')!='sqlite' for d in databases):raise ValueError('pilot accepts synthetic SQLite only')
            terms=document.get('semantic_layer',{}).get('terms',[])
            if not terms:raise ValueError('empty native semantic export')
            (out/'native-export.yaml').write_text(raw,encoding='utf-8')
            receipt.update(status='native_readback_only',upstream_runtime_exercised=True,
                native_export_sha256=hashlib.sha256(raw.encode()).hexdigest(),terms=len(terms),
                readiness=ready,missing_gates=['query positive/negative semantic validation','exact physical fixture binding','M1 frozen Evidence bridge'])
        except Exception as exc:
            receipt.update(status='incomplete',error_type=type(exc).__name__,
                           reason='live readiness/export unavailable; check private configuration and runtime')
    (out/'receipt.json').write_text(json.dumps(receipt,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(receipt,ensure_ascii=True))
    return 0 if receipt['status']!='incomplete' else 2


if __name__=='__main__':raise SystemExit(main())
