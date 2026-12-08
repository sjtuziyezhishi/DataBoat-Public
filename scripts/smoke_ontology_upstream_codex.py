"""Run the genuine pinned upstream structured invocation with Codex.

This is a component smoke, not full compilation/ingest/query acceptance.
"""
import argparse,hashlib,json,os,shutil,sys
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from report_agent.ontology.codex_provider import write_overlay,CodexOntologyProvider

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--upstream',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args();output=args.output.resolve();upstream=args.upstream.resolve()
    if output.exists() or not output.is_relative_to((ROOT/'data/enterprise-local').resolve()):
        parser.error('output must be new and inside ignored data/enterprise-local')
    if output.is_relative_to(upstream):parser.error('do not modify reference upstream')
    output.mkdir(parents=True)
    original=upstream/'auto_ontology/utils/llm_invoke.py'
    receipt={'status':'incomplete','enterprise_database_accessed':False,
             'upstream_end_to_end_passed':False}
    provider=None
    try:
        overlay=output/'llm_invoke.overlay.py';receipt.update(write_overlay(original,overlay))
        runtime=output/'runtime'
        shutil.copytree(upstream/'auto_ontology',runtime/'auto_ontology',ignore=shutil.ignore_patterns('__pycache__'))
        shutil.copyfile(overlay,runtime/'auto_ontology/utils/llm_invoke.py')
        sys.path.insert(0,str(runtime));os.environ['AUTO_ONTOLOGY_REASONING_PROVIDER']='codex'
        from auto_ontology.utils.llm_invoke import get_llm_client,get_non_reasoning_llm_client,safe_invoke_with_structured_output
        from auto_ontology.semantic.models import RawTableTermsResult
        from auto_ontology.semantic.term_extractor import _SYSTEM
        from langchain_core.messages import HumanMessage,SystemMessage
        provider=get_llm_client();fast=get_non_reasoning_llm_client()
        if not isinstance(provider,CodexOntologyProvider) or not isinstance(fast,CodexOntologyProvider):
            raise ValueError('factory overlay not active')
        result=safe_invoke_with_structured_output(provider,[SystemMessage(content=_SYSTEM),HumanMessage(
            content='Synthetic table: Receivables. One row per receivable. Candidate columns: '
                    'receivable_id (unique identifier), balance_cents (current balance in cents), '
                    'actual_sailing_date (nullable actual event date). Assign all columns.')],RawTableTermsResult)
        columns=[a.source_column for term in result.terms for a in term.attributes]
        expected={'receivable_id','balance_cents','actual_sailing_date'}
        if set(columns)!=expected or len(columns)!=len(expected):raise ValueError('column assignment mismatch')
        if hashlib.sha256(original.read_bytes()).hexdigest()!=receipt['original_sha256']:
            raise ValueError('reference source changed')
        receipt.update(status='genuine_upstream_invocation_smoke',terms=result.model_dump(),
                       usage=provider.usage,upstream_component_exercised=True,reference_unchanged=True,
                       runtime_python=sys.version.split()[0])
        code=0
    except Exception as exc:
        receipt['error_type']=type(exc).__name__
        receipt['usage']=provider.usage if provider else []
        if isinstance(exc,ModuleNotFoundError):receipt['missing_module']=exc.name
        code=2
    with (output/'receipt.json').open('x',encoding='utf-8') as stream:json.dump(receipt,stream,indent=2)
    print(json.dumps(receipt,ensure_ascii=False));return code

if __name__=='__main__':raise SystemExit(main())
