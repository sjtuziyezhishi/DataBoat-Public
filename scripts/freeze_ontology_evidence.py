"""Freeze an authenticated native readback against an existing evidence index.

No network, SQL, model invocation or certification is performed here.
"""
import argparse,json,sys
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:sys.path.insert(0,str(ROOT))
from report_agent.evidence.index import NormalizedEvidenceIndex
from report_agent.ontology.bridge import freeze_native_export


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ('export','receipt','index','bindings','output'):
        parser.add_argument('--'+name,required=True,type=Path)
    parser.add_argument('--source-key',required=True,choices=('u9','synthetic'))
    parser.add_argument('--report-id',required=True)
    args=parser.parse_args(argv)
    out=args.output.resolve()
    if not out.is_relative_to((ROOT/'data/enterprise-local').resolve()):
        parser.error('output must stay in ignored data/enterprise-local')
    if out.exists():parser.error('refuse to overwrite output')
    try:
        with args.export.open('rb') as stream:raw=stream.read(1048577)
        receipt=json.loads(args.receipt.read_text(encoding='utf-8'))
        bindings=json.loads(args.bindings.read_text(encoding='utf-8'))
        index=NormalizedEvidenceIndex.load(args.index)
        result=freeze_native_export(raw,receipt,index,bindings['columns'],bindings['sources'],
                                   source_key=args.source_key,report_id=args.report_id)
        out.mkdir(parents=True,exist_ok=False)
        for name,value in (('candidate-evidence-set.json',result['candidate_evidence_set']),
                           ('evidence-pack.json',result['evidence_pack']),
                           ('manager-sidecar.json',result['manager_sidecar']),
                           ('runtime-observations.json',result['runtime_observations']),
                           ('bridge-receipt.json',{k:v for k,v in result.items() if k not in
                               ('candidate_evidence_set','evidence_pack','manager_sidecar','runtime_observations')})):
            with (out/name).open('x',encoding='utf-8') as stream:
                json.dump(value,stream,ensure_ascii=False,indent=2)
    except Exception as exc:
        # Avoid leaking raw model/server text from parse errors to shared logs.
        print(json.dumps({'status':'incomplete','error_type':type(exc).__name__,
                          'reason':'native readback or frozen source binding validation failed'}))
        return 2
    print(json.dumps({'status':'physical_evidence_frozen','bridge_hash':result['bridge_hash'],
        'upstream_end_to_end_passed':False,'enterprise_database_accessed':False,
        'ontology_mappings_published':False}))
    return 0


if __name__=='__main__':raise SystemExit(main())
