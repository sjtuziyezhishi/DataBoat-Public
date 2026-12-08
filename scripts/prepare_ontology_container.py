"""Create a new allowlisted build context. Never copy credentials or .env."""
import argparse,json,shutil,sys
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from report_agent.ontology.codex_provider import write_overlay
from report_agent.ontology.local_model_overlay import write_local_overlays

def prepare(upstream,output):
    upstream=Path(upstream).resolve();output=Path(output).resolve()
    if output.exists() or not output.is_relative_to((ROOT/'data/enterprise-local').resolve()) or output.is_relative_to(upstream):
        raise ValueError('new isolated context inside enterprise-local required')
    output.mkdir(parents=True)
    local=write_local_overlays(upstream,output/'overlays')
    reasoning=write_overlay(upstream/'auto_ontology/utils/llm_invoke.py',output/'overlays/llm_invoke.py')
    for source in (ROOT/'report_agent').rglob('*.py'):
        if source.is_symlink():raise ValueError('symlink in Python source tree')
        target=output/source.relative_to(ROOT)
        target.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(source,target)
    for name in ('Dockerfile.codex-local','Dockerfile.frontend-runtime','requirements-local-models.txt'):
        shutil.copyfile(ROOT/'deploy/auto-ontology'/name,output/name)
    with (output/'.dockerignore').open('x',encoding='utf-8') as stream:
        stream.write('*\n!Dockerfile.codex-local\n!Dockerfile.frontend-runtime\n!requirements-local-models.txt\n!overlays\n!overlays/**\n!report_agent\n!report_agent/**\n')
    receipt={'status':'public_source_context_prepared','local_overlays':local,
             'reasoning_overlay':reasoning,'credentials_copied':False,'runtime_verified':False}
    with (output/'context-receipt.json').open('x',encoding='utf-8') as stream:json.dump(receipt,stream,indent=2)
    return receipt

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--upstream',required=True,type=Path);parser.add_argument('--output',required=True,type=Path)
    args=parser.parse_args()
    try:receipt=prepare(args.upstream,args.output)
    except Exception as exc:
        print(json.dumps({'status':'incomplete','error_type':type(exc).__name__}));return 2
    print(json.dumps(receipt));return 0

if __name__=='__main__':raise SystemExit(main())
