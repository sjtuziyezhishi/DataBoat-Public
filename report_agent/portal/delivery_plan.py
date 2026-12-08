"""A persistent report plan exists independently of database execution success."""
from report_agent.requirements.contracts import artifact_hash


def build_delivery_plan(requirement,candidate,selections=None):
    candidate=candidate or {}
    selected=candidate.get('selected_fields',{}) if selections is None else selections
    contract=candidate.get('query_contract') or {}
    fields=[{'field_id':f['id'],'label':f['label'],'physical_field':selected.get(f['id'])} for f in requirement['fields']]
    plan={'report_id':requirement['report_id'],'revision_id':requirement['revision_id'],
          'candidate_sha256':candidate.get('sha256'),'fields':fields,'scope':requirement.get('scope',{}),
          'state':'executable' if contract else 'preparing_query',
          'sources':[{k:r[k] for k in ('database','schema','table')} for r in contract.get('resources',[])],
          'automatic_business_approval':False}
    plan['sha256']=artifact_hash(plan)
    return plan


def persist_delivery_plan(root,requirement,candidate,selections=None):
    from report_agent.requirements.workflow import _write,_load_checked
    target=root/'delivery-plan.json'
    plan=build_delivery_plan(requirement,candidate,selections)
    if target.exists():
        previous=_load_checked(target)
        if previous!=plan:_write(root/'delivery-plan-history'/(previous['sha256']+'.json'),previous)
    _write(target,plan)
    return plan
