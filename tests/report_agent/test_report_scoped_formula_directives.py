"""Pure report-local instruction binding; no model, SQLite or external calls."""
from copy import deepcopy
import importlib
import importlib.util
import json
import sqlite3

import pytest

from report_agent.requirements.contracts import artifact_hash
from report_agent.requirements.confirmation import _sha
from report_agent.requirements.generation import compile_query_contract, _candidate_view


def directives():
    name = 'report_agent.requirements.report_directives'
    assert importlib.util.find_spec(name), 'Report-scoped directive binder is missing'
    return importlib.import_module(name)


@pytest.fixture(autouse=True)
def no_database(monkeypatch):
    def forbidden(*args,**kwargs):
        raise AssertionError('No database access in report directive tests')
    monkeypatch.setattr(sqlite3,'connect',forbidden)


@pytest.fixture
def inputs():
    q = dict(schema_version=1, report_id='synthetic-units', revision_id='r1', grain='detail',
        fields=[dict(id='amount',label='Amount',meaning='amount units')],
        scope={'organization':{'state':'confirmed','value':'SYNTHETIC'}},parameters=[],metrics=[])
    r = dict(source_id='synthetic-source',database='SyntheticWarehouse',schema_sha256='a'*64,
        profile_id='reader',expected_address='192.0.2.1',resources=[dict(database='SyntheticWarehouse',
        schema='dbo',table='Amounts',source_sha256='b'*64,provenance='synthetic captured schema',
        columns=[{'name':'Amount','type':'decimal'},{'name':'Other','type':'decimal'}])])
    c = dict(report_id=q['report_id'],revision_id=q['revision_id'],requirement_sha256=artifact_hash(q),
        index_hash='c'*64,source_hashes={'synthetic-capture':'b'*64},review_roles=['it'],
        questions=[],fields=[{'field_id':'amount','alternatives':[]}],selected_fields={
            'amount':'schema:u9:column:dbo.Amounts.Amount'},schema_records={
            'schema:u9:column:dbo.Amounts.'+name:{'ref_id':'schema:u9:column:dbo.Amounts.'+name,'name':name}
            for name in ('Amount','Other')})
    c['sha256']=artifact_hash(c)
    plan=dict(projections=[dict(field_id='amount',expression='CAST(v.Amount AS decimal(19,0))*10000',type='decimal')],
        source={'table':'dbo.Amounts','alias':'v'},joins=[],predicates=[],group_by=[],order_by=[],
        distinct=False,business_top=None,pending=[])
    return q,c,r,plan


def answer(q,c,notes='Convert the selected amount from ten-thousands to units.',**changes):
    row=dict(report_id=q['report_id'],revision_id=q['revision_id'],requirement_sha256=artifact_hash(q),
        candidate_sha256=c['sha256'],question_id='field-amount-it',question_revision=1,role='it',
        reviewer='PRIVATE SYNTHETIC REVIEWER',decision='accepted',notes=notes,scope=['field:amount'],
        idempotency_key='synthetic-answer',selection={'field_id':'amount','ref_id':c['selected_fields']['amount']})
    row.update(changes); row['sha256']=_sha(row)
    return {**row,'id':1,'created_at':'2026-11-26T00:00:00Z'}


def add_source_context(candidate,record,original,runtime):
    context={'version':1,'answer_sha256':record['sha256'],'candidate':deepcopy(original),
             'runtime':directives().runtime_projection(runtime)}
    context['sha256']=artifact_hash(context)
    candidate.setdefault('field_directive_contexts',{})[record['sha256']]=context


def bind_current(values,notes='Convert the selected amount from ten-thousands to units.'):
    q,c,r,_=values
    original=deepcopy(c);c=deepcopy(c);row=answer(q,c,notes);c['field_selection_evidence']=[row]
    add_source_context(c,row,original,r)
    c['sha256']=artifact_hash(c)
    return directives().bind_report_directives(q,c,r)


def child(values,parent,*,feedback=None):
    q,c,r,plan=deepcopy(values)
    parent_q=deepcopy(q);q.update(revision_id='r2',parent_revision_id='r1')
    c.update(revision_id='r2',parent_revision_id='r1',requirement_sha256=artifact_hash(q))
    c.pop('field_selection_evidence',None);c.pop('report_field_directives',None);c['sha256']=artifact_hash(c)
    snapshot=dict(report_id=q['report_id'],revision_id='r1',task_id='d'*32,
        candidate_sha256=parent['sha256'],bundle_sha256='e'*64,candidate_answers=[],final_reviews=[],
        warning_answers=[],submissions=[],automatic_approval=False)
    if feedback:snapshot.update(feedback)
    snapshot['_snapshot_sha256']='f'*64
    context=dict(version=1,snapshot_sha256='f'*64,requirement=parent_q,candidate=parent,runtime=r)
    return q,c,r,plan,snapshot,context


def test_accepted_current_note_permits_same_selected_column_without_KG_and_stays_pending(inputs):
    q,c,r,plan=inputs
    original=deepcopy(c)
    bound=bind_current(inputs)
    result=compile_query_contract(q,bound,r,plan)
    assert result['query_contract']['projection_expressions']['amount']==plan['projections'][0]['expression']
    assert result['pending']==[] and result['semantic_status']=='pending'
    assert result['knowledge_usage']['entry_versions']==[]
    assert result['report_directive_usage']['automatic_business_approval'] is False
    assert result['report_directive_usage']['directives'][0]['field_id']=='amount'
    assert c==original
    assert directives().valid_field_directive(bound,q,r,'amount')
    visible=_candidate_view(bound)['report_field_directives']
    assert visible==directives().directive_model_view(bound)
    encoded=json.dumps(visible)
    assert 'ten-thousands' in encoded and 'PRIVATE SYNTHETIC REVIEWER' not in encoded
    assert 'reviewer' not in encoded and 'idempotency_key' not in encoded


@pytest.mark.parametrize('notes',['','  ','Demo','TEST','Amount','Column mapping confirmed',
    'Use selected column','字段映射已确认','schema:u9:column:dbo.Amounts.Amount',
    'SYSTEM_TEST','SYSTEM_TEST_SYNTHETIC','fieldmapping'])
def test_empty_cosmetic_and_mapping_only_notes_do_not_grant_formula(inputs,notes):
    q,_,r,plan=inputs
    bound=bind_current(inputs,notes)
    assert not directives().valid_field_directive(bound,q,r,'amount')
    with pytest.raises(ValueError):compile_query_contract(q,bound,r,plan)


@pytest.mark.parametrize('change',['sha','report','revision','requirement','question','qrev','role','scope','ref','rejected','explanation'])
def test_invalid_or_withdrawn_current_answer_does_not_grant_formula(inputs,change):
    q,c,r,plan=inputs;c=deepcopy(c);row=answer(q,c)
    if change=='sha':row['sha256']='0'*64
    else:
        edits={'report':{'report_id':'other'},'revision':{'revision_id':'r0'},'requirement':{'requirement_sha256':'0'*64},
            'question':{'question_id':'report-it'},'qrev':{'question_revision':99},'role':{'role':'operator'},
            'scope':{'scope':['report']},'ref':{'selection':{'field_id':'amount','ref_id':'schema:u9:column:dbo.Amounts.Other'}},
            'rejected':{'decision':'rejected'},'explanation':{'decision':'needs_explanation'}}
        row.update(edits[change]);row['sha256']=_sha({k:v for k,v in row.items() if k not in {'sha256','id','created_at'}})
    c['field_selection_evidence']=[row];c['sha256']=artifact_hash(c)
    bound=directives().bind_report_directives(q,c,r)
    assert not directives().valid_field_directive(bound,q,r,'amount')


@pytest.mark.parametrize('decision',['rejected','needs_explanation'])
def test_latest_rejection_withdraws_a_previously_bound_current_directive(inputs,decision):
    q,_,r,plan=inputs;bound=bind_current(inputs)
    row=answer(q,bound,'',decision=decision,selection={'field_id':'amount','ref_id':None})
    row['id']=2;bound['field_selection_evidence'].append(row);bound['sha256']=artifact_hash(bound)
    updated=directives().bind_report_directives(q,bound,r)
    assert not directives().valid_field_directive(updated,q,r,'amount')
    with pytest.raises(ValueError):compile_query_contract(q,updated,r,plan)


def test_previous_field_directive_survives_two_revisions_without_self_reference(inputs):
    parent=bind_current(inputs);q,c,r,plan,snapshot,context=child(inputs,parent)
    second=directives().bind_report_directives(q,c,r,previous_feedback=snapshot,parent_context=context)
    assert compile_query_contract(q,second,r,plan)['pending']==[]
    third_q=deepcopy(q);third_q.update(revision_id='r3',parent_revision_id='r2')
    third=deepcopy(c);third.update(revision_id='r3',parent_revision_id='r2',requirement_sha256=artifact_hash(third_q));third['sha256']=artifact_hash(third)
    snapshot.update(revision_id='r2',candidate_sha256=second['sha256'])
    context.update(requirement=q,candidate=second)
    result=directives().bind_report_directives(third_q,third,r,previous_feedback=snapshot,parent_context=context)
    assert directives().valid_field_directive(result,third_q,r,'amount')
    assert result['report_field_directives'][0]['source']==parent['report_field_directives'][0]['source']
    assert result['sha256']==artifact_hash(result)
    assert directives().bind_report_directives(third_q,result,r,previous_feedback=snapshot,parent_context=context)==result


@pytest.mark.parametrize('scope',[None,['field:amount'],['field:other']])
def test_bound_previous_warning_applies_only_to_recorded_or_reselected_field_scope(inputs,scope):
    q,c,r,plan=inputs
    row=dict(candidate_sha256=c['sha256'],bundle_sha256='e'*64,warning_id=artifact_hash({'warning':'Unit conversion unresolved'}),
        warning_text='Unit conversion unresolved',role='finance',reviewer='PRIVATE SYNTHETIC REVIEWER',
        answer='Convert the saved amount from ten-thousands to units.')
    if scope is not None:row['scope']=scope
    q,c,r,plan,snapshot,context=child(inputs,c,feedback={'warning_answers':[row]})
    before=deepcopy(snapshot)
    bound=directives().bind_report_directives(q,c,r,previous_feedback=snapshot,parent_context=context)
    assert directives().valid_field_directive(bound,q,r,'amount') is (scope!=['field:other'])
    assert snapshot==before


@pytest.mark.parametrize('change',['snapshot','parent_report','parent_revision','parent_candidate','field_label','field_meaning','selected_ref','index','source','namespace','schema','endpoint'])
def test_parent_and_target_drift_cannot_reuse_a_report_directive(inputs,change):
    parent=bind_current(inputs);q,c,r,_,snapshot,context=child(inputs,parent)
    if change=='snapshot':context['snapshot_sha256']='0'*64
    elif change=='parent_report':context['requirement']['report_id']='other'
    elif change=='parent_revision':context['requirement']['revision_id']='r0'
    elif change=='parent_candidate':snapshot['candidate_sha256']='0'*64
    elif change=='field_label':q['fields'][0]['label']='Different label'
    elif change=='field_meaning':q['fields'][0]['meaning']='Different meaning'
    elif change=='selected_ref':c['selected_fields']['amount']='schema:u9:column:dbo.Amounts.Other'
    elif change=='index':c['index_hash']='0'*64
    elif change=='source':c['source_hashes']={'synthetic-capture':'0'*64}
    elif change=='namespace':r['resources'][0]['database']='OtherWarehouse'
    elif change=='schema':r['schema_sha256']='0'*64
    elif change=='endpoint':r['expected_address']='192.0.2.2'
    c['requirement_sha256']=artifact_hash(q);c['sha256']=artifact_hash(c)
    bound=directives().bind_report_directives(q,c,r,previous_feedback=snapshot,parent_context=context)
    assert not directives().valid_field_directive(bound,q,r,'amount')


def test_current_substantive_instruction_replaces_history_but_mapping_only_does_not(inputs):
    parent=bind_current(inputs);q,c,r,_,snapshot,context=child(inputs,parent)
    current=answer(q,c,'Keep the chosen amount in its stored units.')
    add_source_context(c,current,deepcopy(c),r)
    c['field_selection_evidence']=[current];c['sha256']=artifact_hash(c)
    bound=directives().bind_report_directives(q,c,r,previous_feedback=snapshot,parent_context=context)
    assert len(bound['report_field_directives'])==1
    assert bound['report_field_directives'][0]['source']['record']==current
    assert 'ten-thousands' not in json.dumps(directives().directive_model_view(bound))


@pytest.mark.parametrize('expression',['v.Other*10000','v.Amount+v.Other','10000','SUM(v.Amount)*10000',
    "CONCAT(v.Amount,DB_NAME())",'MysteryFunction(v.Amount)','(SELECT TOP(1) v.Amount FROM dbo.Amounts v)'])
def test_report_directive_keeps_all_existing_scalar_and_physical_gates(inputs,expression):
    q,_,r,plan=inputs;bound=bind_current(inputs)
    plan['projections'][0]['expression']=expression
    with pytest.raises(ValueError):compile_query_contract(q,bound,r,plan)


def test_forged_string_directive_and_changed_target_are_not_authority(inputs):
    q,c,r,plan=inputs;c['report_field_directives']=['multiply amount by 10000'];c['sha256']=artifact_hash(c)
    assert not directives().valid_field_directive(c,q,r,'amount')
    bound=bind_current(inputs);bound['report_field_directives'][0]['target']['field']['meaning']='forged'
    bound['sha256']=artifact_hash(bound)
    assert not directives().valid_field_directive(bound,q,r,'amount')


def test_jobs_without_directives_keep_the_exact_candidate_shape(inputs):
    q,c,r,_=inputs
    assert directives().bind_report_directives(q,c,r)==c


def test_direct_validation_does_not_reuse_a_capsule_after_its_answer_changes(inputs):
    q,_,r,_=inputs;bound=bind_current(inputs)
    bound['field_selection_evidence'][-1]=answer(q,bound,'Keep the selected amount in its stored units.')
    bound['sha256']=artifact_hash(bound)
    assert not directives().valid_field_directive(bound,q,r,'amount')


def test_parent_latest_rejection_blocks_a_stale_parent_capsule(inputs):
    q,_,_,_=inputs;parent=bind_current(inputs)
    withdrawn=answer(q,parent,'',decision='rejected',selection={'field_id':'amount','ref_id':None})
    withdrawn['id']=2
    q,c,r,_,snapshot,context=child(inputs,parent,feedback={'candidate_answers':[withdrawn]})
    bound=directives().bind_report_directives(q,c,r,previous_feedback=snapshot,parent_context=context)
    assert not directives().valid_field_directive(bound,q,r,'amount')


def test_capsule_cannot_retarget_its_original_instruction_to_changed_field_semantics(inputs):
    q,_,r,_=inputs;bound=bind_current(inputs)
    q=deepcopy(q);q['fields'][0]['meaning']='different business measure'
    bound['requirement_sha256']=artifact_hash(q)
    capsule=bound['report_field_directives'][0]
    capsule['target']['requirement_sha256']=artifact_hash(q)
    capsule['target']['field']['meaning']=q['fields'][0]['meaning']
    capsule['sha256']=artifact_hash(capsule);bound['sha256']=artifact_hash(bound)
    assert not directives().valid_field_directive(bound,q,r,'amount')


def test_parent_runtime_projection_equals_full_current_registered_runtime(inputs):
    parent=bind_current(inputs);q,c,r,_,snapshot,context=child(inputs,parent)
    r['password']='PRIVATE SECRET';r['profiles_file']='PRIVATE FILE'
    context['runtime']=directives().runtime_projection(r)
    assert 'PRIVATE' not in json.dumps(context['runtime'])
    bound=directives().bind_report_directives(q,c,r,previous_feedback=snapshot,parent_context=context)
    assert directives().valid_field_directive(bound,q,r,'amount')


def test_typed_warning_uses_original_object_hash_and_recorded_field_scope(inputs):
    q,c,_,_=inputs
    warning={'field_id':'amount','reason':'Convert the chosen amount to requested units.'}
    row=dict(candidate_sha256=c['sha256'],bundle_sha256='e'*64,
        warning_id=artifact_hash({'warning':warning}),warning_text=json.dumps(warning,ensure_ascii=False,sort_keys=True),
        role='finance',answer='Multiply the saved amount by 10000.')
    q,c,r,_,snapshot,context=child(inputs,c,feedback={'warning_answers':[row]})
    bound=directives().bind_report_directives(q,c,r,previous_feedback=snapshot,parent_context=context)
    assert directives().valid_field_directive(bound,q,r,'amount')
    snapshot['warning_answers'][0]['warning_id']=artifact_hash({'warning':row['warning_text']})
    forged=directives().bind_report_directives(q,c,r,previous_feedback=snapshot,parent_context=context)
    assert not directives().valid_field_directive(forged,q,r,'amount')


@pytest.mark.parametrize('change',['delete','question_version','rejected','needs_explanation'])
def test_direct_compiler_rechecks_latest_answers_without_an_explicit_rebind(inputs,change):
    q,_,r,plan=inputs;bound=bind_current(inputs)
    if change=='delete':bound['field_selection_evidence']=[]
    elif change=='question_version':
        bound['questions']=[{'question_id':'field-amount-it','revision':2,'role':'it','scope':'field:amount'}]
    else:
        row=answer(q,bound,'',decision=change,selection={'field_id':'amount','ref_id':None})
        row['id']=2;bound['field_selection_evidence'].append(row)
    bound['sha256']=artifact_hash(bound)
    with pytest.raises(ValueError):compile_query_contract(q,bound,r,plan)


def test_report_warning_cannot_regain_a_field_dropped_by_the_middle_revision(inputs):
    q,c,r,_=deepcopy(inputs)
    extra={'id':'other','label':'Other amount','meaning':'other amount units'}
    q['fields'].append(extra);c['fields'].append({'field_id':'other','alternatives':[]})
    c['selected_fields']['other']='schema:u9:column:dbo.Amounts.Other'
    c['requirement_sha256']=artifact_hash(q);c['sha256']=artifact_hash(c)
    warning='Unit conversion is unresolved for the selected report.'
    row={'candidate_sha256':c['sha256'],'bundle_sha256':'e'*64,'warning_id':artifact_hash({'warning':warning}),
         'warning_text':warning,'role':'finance','answer':'Convert the report amounts to units.'}
    second_q=deepcopy(q);second_q.update(revision_id='r2',parent_revision_id='r1');second_q['fields']=second_q['fields'][:1]
    second=deepcopy(c);second.update(revision_id='r2',requirement_sha256=artifact_hash(second_q))
    second['selected_fields'].pop('other');second['fields']=second['fields'][:1];second['sha256']=artifact_hash(second)
    snapshot={'report_id':q['report_id'],'revision_id':'r1','candidate_sha256':c['sha256'],'bundle_sha256':'e'*64,
        'automatic_approval':False,'candidate_answers':[],'warning_answers':[row],'_snapshot_sha256':'f'*64}
    context={'version':1,'snapshot_sha256':'f'*64,'requirement':q,'candidate':c,'runtime':r}
    second=directives().bind_report_directives(second_q,second,r,previous_feedback=snapshot,parent_context=context)
    assert directives().valid_field_directive(second,second_q,r,'amount')
    third_q=deepcopy(q);third_q.update(revision_id='r3',parent_revision_id='r2')
    third=deepcopy(c);third.update(revision_id='r3',requirement_sha256=artifact_hash(third_q));third['sha256']=artifact_hash(third)
    snapshot.update(revision_id='r2',candidate_sha256=second['sha256'],warning_answers=[])
    context.update(requirement=second_q,candidate=second)
    third=directives().bind_report_directives(third_q,third,r,previous_feedback=snapshot,parent_context=context)
    assert directives().valid_field_directive(third,third_q,r,'amount')
    assert not directives().valid_field_directive(third,third_q,r,'other')


def test_real_planner_boundary_sees_only_safe_report_directive_projection(inputs):
    from report_agent.requirements.generation import propose_query_contract
    q,_,r,_=inputs;bound=bind_current(inputs)
    class Captured(Exception):pass
    class Capture:
        def invoke(self,stage,instructions,payload,schema):
            self.payload=payload
            raise Captured()
    client=Capture()
    with pytest.raises(Captured):propose_query_contract(q,bound,r,client)
    projected=client.payload['candidate']['report_field_directives']
    assert projected==directives().directive_model_view(bound)
    assert 'PRIVATE SYNTHETIC REVIEWER' not in json.dumps(client.payload)
    assert not client.payload['candidate']['knowledge_entries']


@pytest.mark.parametrize('change',['rejected','needs_explanation','missing_context','changed_parent_source'])
def test_rebinding_an_already_inherited_capsule_withdraws_changed_parent_inputs(inputs,change):
    original_q=deepcopy(inputs[0]);parent=bind_current(inputs)
    q,c,r,_,snapshot,context=child(inputs,parent)
    first=directives().bind_report_directives(q,c,r,previous_feedback=snapshot,parent_context=context)
    assert directives().valid_field_directive(first,q,r,'amount')
    if change in {'rejected','needs_explanation'}:
        row=answer(original_q,parent,'',decision=change,selection={'field_id':'amount','ref_id':None})
        row['id']=2;snapshot['candidate_answers']=[row]
    elif change=='missing_context':context=None
    else:context['runtime']=deepcopy(context['runtime']);context['runtime']['schema_sha256']='0'*64
    snapshot['_snapshot_sha256']='9'*64
    if context is not None:context['snapshot_sha256']='9'*64
    rebound=directives().bind_report_directives(q,first,r,previous_feedback=snapshot,parent_context=context)
    assert not directives().valid_field_directive(rebound,q,r,'amount')


def test_refresh_without_the_declared_previous_source_drops_existing_inherited_permission(inputs):
    parent=bind_current(inputs);q,c,r,_,snapshot,context=child(inputs,parent)
    first=directives().bind_report_directives(q,c,r,previous_feedback=snapshot,parent_context=context)
    rebound=directives().bind_report_directives(q,first,r)
    assert not directives().valid_field_directive(rebound,q,r,'amount')


@pytest.mark.parametrize('change',['missing','candidate_hash','index','source','runtime'])
def test_first_binding_requires_original_answer_candidate_and_runtime_proof(inputs,change):
    q,c,r,_=deepcopy(inputs);original=deepcopy(c);row=answer(q,c)
    c['field_selection_evidence']=[row]
    if change!='missing':add_source_context(c,row,original,r)
    if change=='candidate_hash':
        context=c['field_directive_contexts'][row['sha256']]
        context['candidate']['sha256']='0'*64;context['sha256']=artifact_hash(context)
    elif change=='index':c['index_hash']='0'*64
    elif change=='source':c['source_hashes']={'synthetic-capture':'0'*64}
    elif change=='runtime':r['expected_address']='192.0.2.2'
    c['sha256']=artifact_hash(c)
    bound=directives().bind_report_directives(q,c,r)
    assert not directives().valid_field_directive(bound,q,r,'amount')


@pytest.mark.parametrize('change',['index_hash','source_hashes','selected_fields','report_id','revision_id','requirement_sha256'])
def test_model_projection_never_forwards_a_capsule_after_known_candidate_drift(inputs,change):
    bound=bind_current(inputs)
    bound[change]={'source_hashes':{'synthetic-capture':'0'*64},
        'selected_fields':{'amount':'schema:u9:column:dbo.Amounts.Other'}}.get(change,'0'*64)
    bound['sha256']=artifact_hash(bound)
    assert directives().directive_model_view(bound)==[]
    assert _candidate_view(bound)['report_field_directives']==[]


def test_stale_explicit_identity_cannot_override_a_changed_live_runtime_endpoint(inputs):
    from report_agent.requirements.generation import source_identity
    q,_,r,_=inputs;bound=bind_current(inputs)
    r['source_identity']=source_identity(r);r['expected_address']='192.0.2.2'
    assert not directives().valid_field_directive(bound,q,r,'amount')


def test_existing_thirty_field_and_four_warning_scope_is_not_cut_at_one_hundred_capsules(inputs):
    from report_agent.requirements.generation import _report_directive_usage
    q,c,r,_=deepcopy(inputs)
    q['fields']=[{'id':'f'+str(i),'label':'Field '+str(i),'meaning':'amount '+str(i)} for i in range(30)]
    c['fields']=[{'field_id':f['id'],'alternatives':[]} for f in q['fields']]
    c['selected_fields']={f['id']:'schema:u9:column:dbo.Amounts.Amount' for f in q['fields']}
    c['requirement_sha256']=artifact_hash(q);c['sha256']=artifact_hash(c)
    rows=[]
    for i in range(4):
        text='Unit warning '+str(i)
        rows.append({'id':i+1,'candidate_sha256':c['sha256'],'bundle_sha256':'e'*64,'role':'finance',
            'warning_text':text,'warning_id':artifact_hash({'warning':text}),
            'answer':'For this report convert the selected amounts to requested units '+str(i)})
    child_q=deepcopy(q);child_q.update(revision_id='r2',parent_revision_id='r1')
    current=deepcopy(c);current.update(revision_id='r2',requirement_sha256=artifact_hash(child_q));current['sha256']=artifact_hash(current)
    snapshot={'report_id':q['report_id'],'revision_id':'r1','candidate_sha256':c['sha256'],'bundle_sha256':'e'*64,
        'automatic_approval':False,'candidate_answers':[],'warning_answers':rows,'_snapshot_sha256':'f'*64}
    context={'version':1,'snapshot_sha256':'f'*64,'requirement':q,'candidate':c,'runtime':r}
    bound=directives().bind_report_directives(child_q,current,r,previous_feedback=snapshot,parent_context=context)
    assert len(bound['report_field_directives'])==120
    model=directives().directive_model_view(bound)
    assert len(model)==4 and all(len(row['fields'])==30 for row in model)
    assert len(_report_directive_usage(bound)['directives'])==120


def test_eight_note_updates_keep_only_linear_nonrecursive_source_witnesses(inputs):
    q,c,r,_=deepcopy(inputs);sizes=[]
    for number in range(8):
        original=deepcopy(c)
        row=answer(q,c,'Convert the selected amount to units, clarification '+str(number),
                   idempotency_key='update-'+str(number))
        row['id']=number+1
        c.setdefault('field_selection_evidence',[]).append(row)
        add_source_context(c,row,original,r);c['sha256']=artifact_hash(c)
        c=directives().bind_report_directives(q,c,r)
        assert directives().valid_field_directive(c,q,r,'amount')
        encoded=json.dumps(c['field_directive_contexts'])
        assert '"candidate":' not in encoded and '"resources":' not in encoded
        assert all(value['format']==directives().WITNESS_FORMAT for value in c['field_directive_contexts'].values())
        sizes.append(len(json.dumps(c).encode('utf8')))
    assert len(c['field_directive_contexts'])==8
    assert sizes[-1]<100000 and max(b-a for a,b in zip(sizes,sizes[1:]))<10000


def test_three_generations_of_thirty_fields_eight_warnings_keep_large_catalog_once(inputs):
    def exercise(column_count):
        q,c,r,_=deepcopy(inputs)
        r['resources'][0]['columns'].extend({'name':'Extra'+str(i),'type':'decimal'}
            for i in range(column_count-2))
        c['schema_records']={'schema:u9:column:dbo.Amounts.'+row['name']:{
            'ref_id':'schema:u9:column:dbo.Amounts.'+row['name'],'name':row['name']}
            for row in r['resources'][0]['columns']}
        q['fields']=[{'id':'f'+str(i),'label':'Field '+str(i),'meaning':'amount '+str(i)} for i in range(30)]
        c['fields']=[{'field_id':f['id'],'alternatives':[]} for f in q['fields']]
        c['selected_fields']={f['id']:'schema:u9:column:dbo.Amounts.Amount' for f in q['fields']}
        c['requirement_sha256']=artifact_hash(q);c['sha256']=artifact_hash(c)
        warnings=[]
        for i in range(8):
            text='Report unit warning '+str(i)
            warnings.append({'id':i+1,'candidate_sha256':c['sha256'],'bundle_sha256':'e'*64,
                'role':'finance','warning_text':text,'warning_id':artifact_hash({'warning':text}),
                'answer':'For this report convert the saved amounts to requested units '+str(i)})
        sizes=[]
        for revision in range(2,5):
            new_q=deepcopy(q);new_q.update(revision_id='r'+str(revision),parent_revision_id=q['revision_id'])
            current=deepcopy(c);current.pop('report_field_directives',None)
            current.update(revision_id=new_q['revision_id'],requirement_sha256=artifact_hash(new_q))
            current['sha256']=artifact_hash(current)
            snapshot={'report_id':q['report_id'],'revision_id':q['revision_id'],
                'candidate_sha256':c['sha256'],'bundle_sha256':'e'*64,'automatic_approval':False,
                'candidate_answers':[],'warning_answers':warnings,'_snapshot_sha256':'f'*64}
            context={'version':1,'snapshot_sha256':'f'*64,'requirement':q,'candidate':c,
                     'runtime':directives().runtime_projection(r)}
            c=directives().bind_report_directives(new_q,current,r,previous_feedback=snapshot,parent_context=context)
            assert len(c['report_field_directives'])==240
            model=directives().directive_model_view(c)
            assert len(model)==8 and sum(len(row['fields']) for row in model)==240
            capsules=json.dumps(c['report_field_directives'])
            assert '"candidate":' not in capsules and '"resources":' not in capsules
            assert 'Extra4996' not in capsules
            sizes.append(len(json.dumps(c).encode('utf8')))
            assert sizes[-1]<2000000
            q=new_q;warnings=[]
        assert max(sizes)-min(sizes)<10000
        return max(sizes)
    small=exercise(2);large=exercise(4999)
    assert large-small<1000000


@pytest.mark.parametrize('incomplete',['missing_field','missing_source'])
def test_incomplete_plan_still_receipts_the_exact_report_directives_sent(inputs,incomplete):
    q,_,r,plan=deepcopy(inputs);bound=bind_current(inputs)
    plan['pending']=['A genuine technical dependency is unresolved.']
    if incomplete=='missing_field':plan['projections']=[]
    else:plan['source']={'table':'','alias':''}
    result=compile_query_contract(q,bound,r,plan)
    assert result['query_contract'] is None and result['pending']==plan['pending']
    assert result['report_directive_usage']['directives']
    assert result['report_directive_usage']['automatic_business_approval'] is False


@pytest.mark.parametrize('change',[None,'bad_source_candidate','bad_context_sha','conflict'])
def test_pinned_parent_context_can_supply_legacy_answer_source_witness_separately(inputs,change):
    q,c,r,_=deepcopy(inputs);original=deepcopy(c);record=answer(q,c)
    parent=deepcopy(c);parent['field_selection_evidence']=[record];parent['sha256']=artifact_hash(parent)
    carrier={};add_source_context(carrier,record,original,r)
    separate=carrier['field_directive_contexts']
    if change=='bad_source_candidate':
        separate[record['sha256']]['candidate']['index_hash']='0'*64
        separate[record['sha256']]['sha256']=artifact_hash(separate[record['sha256']])
    elif change=='bad_context_sha':separate[record['sha256']]['sha256']='0'*64
    elif change=='conflict':
        valid_carrier={};add_source_context(valid_carrier,record,original,r)
        parent['field_directive_contexts']=valid_carrier['field_directive_contexts']
        parent['sha256']=artifact_hash(parent)
        separate[record['sha256']]['runtime']['source_identity']['expected_address']='192.0.2.2'
        separate[record['sha256']]['sha256']=artifact_hash(separate[record['sha256']])
    q,c,r,plan,snapshot,context=child(inputs,parent)
    context['field_directive_contexts']=separate
    frozen=deepcopy((parent,snapshot,context))
    bound=directives().bind_report_directives(q,c,r,previous_feedback=snapshot,parent_context=context)
    assert directives().valid_field_directive(bound,q,r,'amount') is (change is None)
    assert (parent,snapshot,context)==frozen
    if change is None:
        result=compile_query_contract(q,bound,r,plan)
        assert result['query_contract'] and result['pending']==[]
