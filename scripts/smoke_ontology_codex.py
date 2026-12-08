"""One synthetic Codex provider call. Never accesses enterprise databases."""
import argparse,json,sys
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from pydantic import BaseModel,ConfigDict
from report_agent.ontology.codex_provider import codex_client_from_environment

class SyntheticAnswer(BaseModel):
    model_config=ConfigDict(extra='forbid')
    total_cents:int
    grain:str
    null_date_policy:str

def main():
    parser=argparse.ArgumentParser();parser.add_argument('--output',required=True,type=Path)
    args=parser.parse_args();output=args.output.resolve()
    if not output.is_relative_to((ROOT/'data/enterprise-local').resolve()) or output.exists():
        parser.error('output must be a new file under data/enterprise-local')
    provider=codex_client_from_environment()
    try:
        answer=provider.with_structured_output(SyntheticAnswer).invoke(
            'Synthetic data only: receivable R1 and R2 each have balance 1000000 cents. '
            'Each has 3 payment plans, amounts 300000,300000,400000 cents. '
            'One actual_sailing_date is NULL. Return total receivable balance in cents '
            'without join fanout or SUM(DISTINCT amount), state aggregation grain and '
            'a policy preserving unknown actual sailing dates. Do not use tools.')
        receipt={'status':'codex_provider_smoke','answer':answer.model_dump(),
                 'amount_check_passed':answer.total_cents==2000000,'usage':provider.usage,
                 'upstream_framework_exercised':False,'enterprise_database_accessed':False}
        code=0 if receipt['amount_check_passed'] else 2
    except Exception as exc:
        receipt={'status':'incomplete','error_type':type(exc).__name__,
                 'usage':provider.usage,
                 'upstream_framework_exercised':False,'enterprise_database_accessed':False}
        code=2
    output.parent.mkdir(parents=True,exist_ok=True)
    with output.open('x',encoding='utf-8') as stream:json.dump(receipt,stream,indent=2)
    print(json.dumps(receipt,ensure_ascii=False));return code

if __name__=='__main__':raise SystemExit(main())
