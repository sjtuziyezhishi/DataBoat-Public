"""Physical options and candidate-bound selection evidence; no inferred business approval."""
from copy import deepcopy
from .contracts import artifact_hash
from report_agent.evidence.schema_scope import table_owner,COLUMN_PREFIX,TABLE_PREFIX


def column_options(candidate):
    records=candidate.get('schema_records',{})
    if isinstance(records,list):records={r['ref_id']:r for r in records}
    result={}
    for ref,r in records.items():
        if not ref.startswith(COLUMN_PREFIX):continue
        owner=table_owner(ref)
        result[ref]={'ref_id':ref,'name':r['name'],'label':r.get('display_name') or r['name'],
                     'table_ref':owner,'table':owner[len(TABLE_PREFIX):],
                     'verified_in_database':r.get('verified_in_database',False),
                     'semantic_status':'待人工确认'}
    # Compatibility with earlier candidates which retained alternatives only.
    for field in candidate.get('fields',[]):
        for r in field.get('alternatives',[]):
            ref=r['ref_id']
            if ref in result or not ref.startswith(COLUMN_PREFIX):continue
            owner=table_owner(ref)
            result[ref]={'ref_id':ref,'name':r['name'],'label':r.get('label') or r['name'],
                         'table_ref':owner,'table':owner[len(TABLE_PREFIX):],
                         'verified_in_database':False,'semantic_status':'待人工确认'}
    return sorted(result.values(),key=lambda r:(r['table'].casefold(),r['name'].casefold()))


def review_roles(candidate):
    return ('it',) if candidate.get('review_roles') == ['it'] else ('finance','it')


def questions(candidate):
    result=[q for q in candidate['questions'] if q['role'] in review_roles(candidate)]
    ids={q['question_id'] for q in result}
    for field in candidate.get('fields',[]):
        for role in review_roles(candidate):
            qid='field-'+field['field_id']+'-'+role
            if qid not in ids:
                result.append({'question_id':qid,'revision':1,'role':role,
                               'scope':'field:'+field['field_id'],'text':'选择该业务字段的物理候选列'})
    return result


def summary(candidate,confirmation):
    roles={r:{} for r in review_roles(candidate)}
    known={o['ref_id'] for o in column_options(candidate)}
    # These exact field choices remain evidence, never whole-report approval.
    evidence=candidate.get('field_selection_evidence',[])+confirmation.get('current_answers',[])
    for record in evidence:
        selection=record.get('selection')
        if not isinstance(selection,dict) or record['role'] not in roles:continue
        field=selection.get('field_id')
        if field not in {f['field_id'] for f in candidate.get('fields',[])}:continue
        if selection.get('ref_id') is not None and selection['ref_id'] not in known:continue
        roles[record['role']][field]=deepcopy(record)
    fields=[f['field_id'] for f in candidate.get('fields',[])]
    consensus={};conflicts=[]
    returned=[];needs_explanation=[]
    for field in fields:
        answers=[roles[r].get(field) for r in review_roles(candidate)]
        if any(r and r['decision']=='rejected' for r in answers):returned.append(field)
        if any(r and r['decision']=='needs_explanation' for r in answers):needs_explanation.append(field)
        if all(r and r['decision']=='accepted' for r in answers):
            refs={r['selection']['ref_id'] for r in answers}
            if len(refs)==1:consensus[field]=refs.pop()
            else:conflicts.append(field)
    return {'roles':roles,'consensus':consensus,'conflicts':conflicts,
            'returned_fields':returned,'needs_explanation_fields':needs_explanation,
            'complete':bool(fields) and len(consensus)==len(fields),
            'sha256':artifact_hash({'roles':roles})}
