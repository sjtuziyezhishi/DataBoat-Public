"""Finite source-only evidence revisions cannot invent catalogue facts or approvals."""
from dataclasses import dataclass
from types import SimpleNamespace
import json
import pytest

from report_agent.evaluation.catalog_batch import _index
from report_agent.evidence.preparation_feedback import EvidenceFeedbackService

@dataclass
class Usage:
    total_tokens:int=11

def initial():
    return _index([{'TABLE_SCHEMA':'dbo','TABLE_NAME':'head','TABLE_TYPE':'BASE TABLE'}],
                  {'dbo.head':[{'COLUMN_NAME':'ID','DATA_TYPE':'int','ORDINAL_POSITION':1}]})

class Client:
    def __init__(self,decision):self.decision=decision;self.calls=[]
    def invoke(self,*args):
        self.calls.append(args)
        return SimpleNamespace(data=self.decision,usage=Usage())

class Transport:
    def __init__(self):self.calls=[]
    def fetch(self,sql,limit):
        self.calls.append((sql,limit))
        if 'INFORMATION_SCHEMA.COLUMNS' in sql:
            name='line' if "TABLE_NAME=N'line'" in sql else 'head'
            cols=['ID','Head','Qty'] if name=='line' else ['ID']
            return [{'TABLE_SCHEMA':'dbo','TABLE_NAME':name,'COLUMN_NAME':col,'DATA_TYPE':'int','ORDINAL_POSITION':i}
                    for i,col in enumerate(cols,1)]
        if 'entity_count' in sql:
            return [{'entity_count':2,'matched_entities':2,'covered_entities':2,'fanout_entities':0,
                     'ambiguous_entities':0,'key_missing_entities':0,'no_target_entities':0,'blank_target_entities':0}]
        return [{'ID':1}]

INVENTORY=[{'TABLE_SCHEMA':'dbo','TABLE_NAME':name,'TABLE_TYPE':'BASE TABLE'} for name in ['head','line']]
def decision(**kwargs):
    return {'action':'revise','tables':['dbo.head','dbo.line'],'scope':None,'proposals':[],
            'samples':[],'pending':['Status definition remains unknown'],'rationale':'Investigate source population',**kwargs}
def service(tmp_path,value,**kwargs):
    return EvidenceFeedbackService(Client(value),INVENTORY,Transport(),tmp_path,**kwargs)
def revise(s):return s.revise(initial(),source={'source_sql':'SELECT ID FROM head','source_parameters':[]},rejection={'reason':'missing population'},revision=1)

def test_complete_schema_revision_persists_all_hashes_and_unknowns(tmp_path):
    s=service(tmp_path,decision());r=revise(s)
    assert r.changed and r.index.index_hash!=initial().index_hash
    assert sum(x.ref_id.startswith('schema:u9:column:') for x in r.index.records)==4
    assert r.total_tokens==11 and r.pending
    assert r.decision['action']=='revise' and r.index.config['origin']=='live-u9-catalog'
    audit=json.loads((tmp_path/'revision-1'/'result.json').read_text())
    assert audit['input_index_hash']==initial().index_hash and audit['output_index_hash']==r.index.index_hash
    assert audit['source_sha256'] and audit['business_approved'] is False
    assert (tmp_path/'revision-1'/'initial-index.json').exists()
    assert (tmp_path/'revision-1'/'followup-index.json').exists()
    assert len(s.transport.calls)==2


def test_feedback_keeps_transport_namespace_bindings_in_frozen_index(tmp_path):
    from report_agent.evidence.index import NormalizedEvidenceIndex
    s=service(tmp_path,decision())
    def export(index):
        return NormalizedEvidenceIndex(index.version,index.records,index.source_hashes,
              {**index.config,'physical_namespace_bindings':[{'fixture':'registered-source'}]})
    s.transport.export_namespace_bindings=export
    result=revise(s)
    assert result.index.config['physical_namespace_bindings']==[{'fixture':'registered-source'}]

@pytest.mark.parametrize('tables',[['dbo.fabricated'],['other.head'],['dbo.head']*2,[]])
def test_unknown_duplicate_or_empty_tables_never_reach_transport(tmp_path,tables):
    s=service(tmp_path,decision(tables=tables));r=revise(s)
    assert not r.changed and r.pending and s.transport.calls==[]

@pytest.mark.parametrize('limit_kwargs',[{'table_budget':1},{'max_schema_records':3}])
def test_round_budget_cannot_be_widened_or_closure_truncated(tmp_path,limit_kwargs):
    s=service(tmp_path,decision(),**limit_kwargs);r=revise(s)
    assert not r.changed and r.index.index_hash==initial().index_hash
    assert r.pending

def test_metadata_sentinel_rejects_incomplete_table(tmp_path):
    s=service(tmp_path,decision(tables=['dbo.line']),max_schema_records=4)
    s.transport.fetch=lambda sql,limit:[{'COLUMN_NAME':'x'}]*limit
    r=revise(s);assert not r.changed

def test_pending_and_finish_do_not_probe(tmp_path):
    for i,action in enumerate(['pending','finish']):
        s=service(tmp_path/str(i),decision(action=action,tables=[]));r=revise(s)
        assert not r.changed and s.transport.calls==[] and r.pending

def test_source_credentials_and_evaluator_payload_are_rejected_before_model(tmp_path):
    s=service(tmp_path,decision())
    for source in [{'credentials_file':'/private/secret'},{'evaluator_job':'gold.json'}]:
        with pytest.raises(ValueError):s.revise(initial(),source=source,rejection={},revision=1)
    assert s.client.calls==[]

def test_path_only_measured_structure_is_frozen_and_not_business_equivalence(tmp_path):
    proposal={'path_id':'head-line','purpose':'Measure proposed source population relation',
              'joins':[{'table':'dbo.line','on':[{'left_alias':'r','left_column':'ID','right_column':'Head'}]}],
              'value_alias':'j1','value_column':'Qty','target_key':'ID'}
    s=service(tmp_path,decision(scope={'root_table':'dbo.head','entity_keys':['ID'],'filters':[]},proposals=[proposal]))
    r=revise(s);assert r.changed
    obs=r.index.config['runtime_observations'];assert obs['source_bundle_hash']
    assert obs['observations'][0]['metrics']['business_equivalence_verified'] is False
    assert obs['observations'][0]['metrics']['measurement']=='verified_structural_path'
    assert (tmp_path/'revision-1'/'path-investigation.json').exists()
    assert len(r.receipts)==3

def test_forged_metrics_in_model_decision_rejected(tmp_path):
    d=decision();d['metrics']={'covered_entities':999}
    s=service(tmp_path,d);r=revise(s);assert not r.changed and s.transport.calls==[]

def test_repeated_revision_directory_cannot_overwrite_attempt(tmp_path):
    s=service(tmp_path,decision());revise(s)
    with pytest.raises(FileExistsError):revise(s)

def test_limits_are_finite_and_never_above_admin_caps(tmp_path):
    for kw in [{'table_budget':21},{'max_schema_records':5001},{'retrieval_budget':41},{'max_probes':4}]:
        with pytest.raises(ValueError):service(tmp_path,decision(),**kw)

def test_unsafe_path_never_executes_unregistered_query(tmp_path):
    proposal={'path_id':'p','purpose':'bad','joins':[{'table':'other.secret','on':[]}],
              'value_alias':'j1','value_column':'Qty','target_key':'ID'}
    s=service(tmp_path,decision(scope={'root_table':'dbo.head','entity_keys':['ID'],'filters':[]},proposals=[proposal]))
    r=revise(s)
    assert r.changed  # Complete catalogue may still be adopted; unsafe path is pending.
    assert all('INFORMATION_SCHEMA.COLUMNS' in sql for sql,_ in s.transport.calls)
    investigation=json.loads((tmp_path/'revision-1/path-investigation.json').read_text())
    assert investigation['attempts'][0]['status']=='failed'
    assert not r.index.config.get('runtime_observations',{}).get('observations')
    assert any(isinstance(x,dict) and x.get('kind')=='unproved_path_hypothesis' for x in r.pending)

def test_runtime_failure_is_redacted_and_usage_retained(tmp_path):
    s=service(tmp_path,decision())
    class Failure(ValueError):pass
    error=Failure('secret database row or credential detail');error.usages=[Usage(7)]
    def fail(*a):raise error
    s.client.invoke=fail;r=revise(s)
    assert not r.changed and r.total_tokens==7
    assert 'secret database row' not in (tmp_path/'revision-1/failure.json').read_text()

def test_numeric_text_metrics_are_normalized_with_raw_receipt_retained(tmp_path):
    proposal={'path_id':'p','purpose':'measure','joins':[{'table':'dbo.line','on':[{'left_alias':'r','left_column':'ID','right_column':'Head'}]}],
              'value_alias':'j1','value_column':'Qty','target_key':'ID'}
    s=service(tmp_path,decision(scope={'root_table':'dbo.head','entity_keys':['ID'],'filters':[]},proposals=[proposal]))
    fetch=s.transport.fetch
    def numeric_text(sql,limit):
        rows=fetch(sql,limit)
        return [{k:str(v) for k,v in row.items()} for row in rows] if 'entity_count' in sql else rows
    s.transport.fetch=numeric_text;r=revise(s)
    assert r.index.config['runtime_observations']['observations'][0]['metrics']['entity_count']==2
    receipt=r.receipts[-1];assert receipt['raw_rows'][0]['entity_count']=='2' and receipt['rows'][0]['entity_count']==2

def test_source_input_length_prevents_model_call_without_truncation(tmp_path):
    s=service(tmp_path,decision())
    with pytest.raises(ValueError):s.revise(initial(),source={'source_sql':'测'*400000},rejection={},revision=1)
    assert s.client.calls==[]

def test_measured_sample_is_supplied_via_frozen_observation_bundle(tmp_path):
    s=service(tmp_path,decision(samples=[{'table':'dbo.head','columns':['ID']}]))
    r=revise(s)
    obs=r.index.config['runtime_observations'];assert obs['source_bundle_hash']
    assert obs['observations'][0]['metrics']['population_coverage_verified'] is False
    assert json.loads(obs['observations'][0]['metrics']['sample_rows_json'])==[{'ID':1}]

def test_physical_ordinal_gaps_from_dropped_columns_are_not_incomplete_schema(tmp_path):
    s=service(tmp_path,decision());fetch=s.transport.fetch
    def gaps(sql,limit):
        rows=fetch(sql,limit)
        if 'INFORMATION_SCHEMA' in sql:
            rows=[{**row,'ORDINAL_POSITION':row['ORDINAL_POSITION']*2} for row in rows]
        return rows
    s.transport.fetch=gaps;r=revise(s);assert r.changed
    assert sum(x.ref_id.startswith('schema:u9:column:') for x in r.index.records)==4

@pytest.mark.parametrize('proposals,samples', [([{}]*4,[]),([],[{}]*4)])
def test_model_cannot_widen_nested_execution_attempt_limits(tmp_path,proposals,samples):
    s=service(tmp_path,decision(proposals=proposals,samples=samples));r=revise(s)
    assert not r.changed and not s.transport.calls

def test_parameter_binding_escapes_source_value_without_executing_extra_statement(tmp_path):
    proposal={'path_id':'p','purpose':'measure','joins':[{'table':'dbo.line','on':[{'left_alias':'r','left_column':'ID','right_column':'Head'}]}],
              'value_alias':'j1','value_column':'Qty','target_key':'ID'}
    scope={'root_table':'dbo.head','entity_keys':['ID'],'filters':[{'column':'ID','op':'=','value':"'; DROP TABLE secret;--"}]}
    s=service(tmp_path,decision(scope=scope,proposals=[proposal]));r=revise(s)
    import sqlglot
    probes=[sql for sql,_ in s.transport.calls if 'entity_count' in sql]
    from report_agent.evidence.preparation_feedback import _bind
    from report_agent.evidence.paths import compile_path
    compiled=compile_path(proposal,{'dbo.head':['ID'],'dbo.line':['ID','Head','Qty']},scope)
    assert len(sqlglot.parse(_bind(compiled['probe_sql'],compiled['parameters']),read='tsql'))==1
    # The existing physical gate may conservatively reject suspicious literal text.
    # It must never be bypassed merely because binding itself is safe.
    assert not probes or len(probes)==1 and len(sqlglot.parse(probes[0],read='tsql'))==1
    if not probes:assert any(isinstance(x,dict) and x.get('kind')=='unproved_path_hypothesis' for x in r.pending)

def test_zero_probe_and_sample_policy_supports_catalog_only_revision(tmp_path):
    s=service(tmp_path,decision(),max_probes=0,max_samples=0)
    r=revise(s);assert r.changed and len(s.transport.calls)==2
    s=service(tmp_path/'rejected',decision(samples=[{'table':'dbo.head','columns':['ID']}]),max_samples=0)
    r=revise(s);assert not r.changed and not s.transport.calls

def test_known_rejected_decision_retains_complete_usage(tmp_path):
    s=service(tmp_path,decision(tables=['dbo.fabricated']));r=revise(s)
    assert not r.changed and r.total_tokens==11 and r.usage_complete is True
    assert json.loads((tmp_path/'revision-1/result.json').read_text())['usage_complete'] is True

def test_feedback_runtime_failure_without_usage_is_explicitly_incomplete(tmp_path):
    s=service(tmp_path,decision())
    def fail(*args):raise RuntimeError('network failure before usage')
    s.client.invoke=fail;r=revise(s)
    assert not r.changed and r.total_tokens==0 and r.usage_complete is False
    assert json.loads((tmp_path/'revision-1/result.json').read_text())['usage_complete'] is False

def test_known_single_failure_usage_is_not_dropped(tmp_path):
    s=service(tmp_path,decision())
    error=RuntimeError('terminal structured output failure');error.usage=Usage(7)
    def fail(*args):raise error
    s.client.invoke=fail;r=revise(s)
    assert r.total_tokens==7 and r.usage_complete is True

def test_explicit_partial_failure_usage_stays_incomplete(tmp_path):
    s=service(tmp_path,decision())
    error=RuntimeError('known earlier call, unknown final call');error.usages=(Usage(7),);error.usage_complete=False
    def fail(*args):raise error
    s.client.invoke=fail;r=revise(s)
    assert r.total_tokens==7 and r.usage_complete is False

def test_equal_usage_values_from_distinct_failed_calls_are_both_counted(tmp_path):
    s=service(tmp_path,decision())
    error=RuntimeError('both attempts known');error.usages=(Usage(7),Usage(7));error.usage_complete=True
    def fail(*args):raise error
    s.client.invoke=fail;r=revise(s)
    assert r.total_tokens==14 and len(r.usages)==2 and r.usage_complete is True

@pytest.mark.parametrize('outcome',['empty','no_values','fanout','execution_failed'])
@pytest.mark.parametrize('keep_sample',[False,True])
def test_unusable_path_keeps_valid_prior_index_and_explicit_pending(tmp_path,outcome,keep_sample):
    from report_agent.execution.shared_validation import validated_supporting_refs
    proposal={'path_id':'p','purpose':'measure','joins':[{'table':'dbo.line','on':[{'left_alias':'r','left_column':'ID','right_column':'Head'}]}],
              'value_alias':'j1','value_column':'Qty','target_key':'ID'}
    s=service(tmp_path,decision(scope={'root_table':'dbo.head','entity_keys':['ID'],'filters':[]},proposals=[proposal],
        samples=[{'table':'dbo.head','columns':['ID']}] if keep_sample else []))
    fetch=s.transport.fetch
    def outcomes(sql,limit):
        if 'entity_count' not in sql:return fetch(sql,limit)
        if outcome=='execution_failed':raise RuntimeError('failed actual readonly execution')
        n=0 if outcome=='empty' else 2
        return [{'entity_count':n,'matched_entities':n,'covered_entities':0,
                 'fanout_entities':0 if outcome=='no_values' else n,'ambiguous_entities':0,'key_missing_entities':0,
                 'no_target_entities':0,'blank_target_entities':n if outcome=='no_values' else 0}]
    s.transport.fetch=outcomes;r=revise(s)
    assert r.changed  # Successful complete metadata remains usable after inconclusive probes.
    refs={x.ref_id for x in r.index.records}
    supported=validated_supporting_refs(r.index.config.get('runtime_observations'),refs)
    assert len(supported)==(1 if keep_sample else 0)
    if keep_sample:
        assert r.index.config['runtime_observations']['observations'][0]['metrics']['measurement']=='bounded_readonly_sample'
    assert any(isinstance(x,dict) and x.get('kind')=='unproved_path_hypothesis' for x in r.pending)
    investigation=json.loads((tmp_path/'revision-1/path-investigation.json').read_text())
    assert investigation['paths']==[]

def test_failed_first_metadata_query_has_attempt_receipt_without_new_facts(tmp_path):
    s=service(tmp_path,decision())
    def fail(sql,limit):raise RuntimeError('private database message must not be copied')
    s.transport.fetch=fail;r=revise(s)
    assert not r.changed and not r.receipts and r.queries_attempted==1
    attempts=json.loads((tmp_path/'revision-1/query-attempts.json').read_text())
    assert attempts[0]['status']=='execution_failed' and attempts[0]['error_type']=='RuntimeError'
    assert attempts[0]['probe_kind']=='complete_catalogue_capture' and attempts[0]['sql'].startswith('SELECT TOP')
    assert attempts[0]['query_sha256'] and attempts[0]['max_rows']==5001
    assert 'private database message' not in (tmp_path/'revision-1/query-attempts.json').read_text()
    result=json.loads((tmp_path/'revision-1/result.json').read_text());assert result['queries_attempted']==1

@pytest.mark.parametrize('kind',['sample','path'])
def test_failed_optional_query_is_recorded_as_attempt_not_success(tmp_path,kind):
    proposal={'path_id':'p','purpose':'measure','joins':[{'table':'dbo.line','on':[{'left_alias':'r','left_column':'ID','right_column':'Head'}]}],
              'value_alias':'j1','value_column':'Qty','target_key':'ID'}
    d=decision(samples=[{'table':'dbo.head','columns':['ID']}] if kind=='sample' else [],
        scope={'root_table':'dbo.head','entity_keys':['ID'],'filters':[]} if kind=='path' else None,
        proposals=[proposal] if kind=='path' else [])
    s=service(tmp_path,d);fetch=s.transport.fetch
    def fail_optional(sql,limit):
        if 'INFORMATION_SCHEMA.COLUMNS' not in sql:raise RuntimeError('private error')
        return fetch(sql,limit)
    s.transport.fetch=fail_optional;r=revise(s)
    assert r.queries_attempted==3
    attempts=json.loads((tmp_path/'revision-1/query-attempts.json').read_text())
    assert [x['status'] for x in attempts]==['response_received','response_received','execution_failed']
    assert attempts[-1]['probe_kind']==('bounded_sample' if kind=='sample' else 'structural_path')
    assert all(x.get('status')=='ok' and x.get('probe_kind')=='complete_catalogue_capture' for x in r.receipts)

def path_proposal(**changes):
    value={'path_id':'p','purpose':'measure proposed source relationship',
        'joins':[{'table':'dbo.line','on':[{'left_alias':'r','left_column':'ID','right_column':'Head','comparison':'native'}]}],
        'value_alias':'j1','value_column':'Qty','target_key':'ID'}
    return {**value,**changes}

def test_feedback_schema_and_instructions_explain_compiler_alias_protocol():
    from report_agent.evidence.preparation_feedback import FEEDBACK_DECISION_SCHEMA,FEEDBACK_INSTRUCTIONS
    scope=FEEDBACK_DECISION_SCHEMA['properties']['scope']['anyOf'][0]
    prop=FEEDBACK_DECISION_SCHEMA['properties']['proposals']['items']
    joins=prop['properties']['joins'];on=joins['items']['properties']['on']
    assert joins['minItems']==on['minItems']==scope['properties']['entity_keys']['minItems']==1
    assert on['items']['properties']['left_alias']['enum']==['r','j1','j2','j3']
    assert prop['properties']['value_alias']['enum']==['j1','j2','j3','j4']
    assert 'root alias r' in FEEDBACK_INSTRUCTIONS and 'j1' in FEEDBACK_INSTRUCTIONS and 'unqualified' in FEEDBACK_INSTRUCTIONS
    assert 'terminal' in prop['properties']['value_alias']['description']

@pytest.mark.parametrize('left_alias,value_alias',[('t0','j1'),('j1','j1'),('r','t1')])
def test_invalid_or_future_alias_is_rejected_without_silent_renaming(tmp_path,left_alias,value_alias):
    prop=path_proposal(value_alias=value_alias)
    prop['joins'][0]['on'][0]['left_alias']=left_alias
    s=service(tmp_path,decision(scope={'root_table':'dbo.head','entity_keys':['ID'],'filters':[]},proposals=[prop]))
    r=revise(s)
    assert r.decision['proposals'][0]==prop
    assert not [sql for sql,_ in s.transport.calls if 'entity_count' in sql]
    assert any(isinstance(x,dict) and x.get('kind')=='unproved_path_hypothesis' for x in r.pending)


def test_revision_two_sees_prior_failed_hypothesis_with_exact_current_index_pin(tmp_path):
    invalid=path_proposal();invalid['joins'][0]['on'][0]['left_alias']='t0'
    s=service(tmp_path,decision(scope={'root_table':'dbo.head','entity_keys':['ID'],'filters':[]},proposals=[invalid]))
    first=revise(s)
    s.client.decision=decision(action='pending',tables=[])
    s.revise(first.index,source={'source_sql':'SELECT ID FROM head','source_parameters':[]},rejection={'reason':'still pending'},revision=2)
    payload=s.client.calls[-1][2];history=payload['prior_investigation']
    assert history['available'] and history['previous_output_index_hash']==first.index.index_hash
    assert history['evidence_status']=='unmeasured_prior_hypotheses_and_attempt_history'
    assert history['decision']['proposals'][0]['joins'][0]['on'][0]['left_alias']=='t0'
    assert history['path_attempts'][0]['status']=='failed'
    assert history['path_attempts'][0]['error_code']=='column or earlier alias outside catalog'
    assert history['file_sha256']['decision.json'] and history['file_sha256']['path-investigation.json']
    assert history['business_approved'] is False and history['may_authorize_physical_identifiers'] is False


def test_revision_two_does_not_read_stale_history_as_current_evidence(tmp_path):
    s=service(tmp_path,decision());first=revise(s);calls=len(s.client.calls)
    with pytest.raises(ValueError,match='previous output index'):
        s.revise(initial(),source={'source_sql':'SELECT ID FROM head','source_parameters':[]},rejection={},revision=2)
    assert len(s.client.calls)==calls


def test_visible_runtime_samples_are_closed_to_captured_refs_and_hash_bound(tmp_path):
    from report_agent.evidence.preparation_feedback import _sha
    s=service(tmp_path,decision(samples=[{'table':'dbo.head','columns':['ID']},{'table':'dbo.line','columns':['ID']}]))
    first=revise(s)
    s2=service(tmp_path/'other',decision(action='pending',tables=[]))
    source={'source_sql':'SELECT ID FROM head','active_schema_refs':['schema:u9:table:dbo.head','schema:u9:column:dbo.head.ID']}
    s2.revise(first.index,source=source,rejection={},revision=1)
    bundle=s2.client.calls[0][2]['runtime_observations']
    assert len(bundle['observations'])==1
    assert all(set(x['schema_refs'])<={'schema:u9:table:dbo.head','schema:u9:column:dbo.head.ID'} for x in bundle['observations'])
    assert bundle['source_bundle_hash']==_sha({k:v for k,v in bundle.items() if k!='source_bundle_hash'})
    assert bundle['projection']['original_source_bundle_hash']==first.index.config['runtime_observations']['source_bundle_hash']
    assert bundle['projection']['new_measurement_performed'] is False


def test_tampered_runtime_packet_is_not_offered_to_feedback_model(tmp_path):
    from report_agent.evidence.index import NormalizedEvidenceIndex
    s=service(tmp_path,decision(samples=[{'table':'dbo.head','columns':['ID']}]))
    first=revise(s);cfg=dict(first.index.config);cfg['runtime_observations']=json.loads(json.dumps(cfg['runtime_observations']))
    cfg['runtime_observations']['observations'][0]['metrics']['sample_row_count']=999
    changed=NormalizedEvidenceIndex(first.index.version,first.index.records,first.index.source_hashes,cfg)
    s2=service(tmp_path/'tampered',decision(action='pending',tables=[]))
    with pytest.raises(ValueError,match='sealed observation packet'):
        s2.revise(changed,source={},rejection={},revision=1)
    assert not s2.client.calls

@pytest.mark.parametrize('filename',['decision.json','pending.json','path-investigation.json'])
def test_prior_hypothesis_history_rejects_changed_pinned_artifacts_before_model(tmp_path,filename):
    invalid=path_proposal();invalid['joins'][0]['on'][0]['left_alias']='t0'
    s=service(tmp_path,decision(scope={'root_table':'dbo.head','entity_keys':['ID'],'filters':[]},proposals=[invalid]))
    first=revise(s);calls=len(s.client.calls);p=tmp_path/'revision-1'/filename
    value=json.loads(p.read_text())
    if filename=='decision.json':value['rationale']='changed history'
    elif filename=='pending.json':value.append('invented historical conclusion')
    else:value['attempts'][0]['status']='measured'
    p.write_text(json.dumps(value))
    with pytest.raises(ValueError):
        s.revise(first.index,source={'source_sql':'SELECT ID FROM head','source_parameters':[]},rejection={},revision=2)
    assert len(s.client.calls)==calls


def test_history_content_is_bounded_without_truncating_proposals_or_promoting_it(tmp_path):
    s=service(tmp_path,decision(pending=['Unmeasured condition. '*4000]));first=revise(s)
    s.client.decision=decision(action='pending',tables=[])
    s.revise(first.index,source={'source_sql':'SELECT ID FROM head','source_parameters':[]},rejection={},revision=2)
    history=s.client.calls[-1][2]['prior_investigation']
    assert history['available'] is False and history['reason']=='prior_history_exceeds_65536_byte_budget'
    assert history['file_sha256']['pending.json'] and history['previous_output_index_hash']==first.index.index_hash


def test_documented_multi_join_aliases_compile_without_renaming(tmp_path):
    p=path_proposal(joins=[
        {'table':'dbo.line','on':[{'left_alias':'r','left_column':'ID','right_column':'Head','comparison':'native'}]},
        {'table':'dbo.line','on':[{'left_alias':'j1','left_column':'ID','right_column':'Head','comparison':'native'}]}],value_alias='j2')
    s=service(tmp_path,decision(scope={'root_table':'dbo.head','entity_keys':['ID'],'filters':[]},proposals=[p]))
    r=revise(s);assert r.decision['proposals'][0]==p
    assert len([sql for sql,_ in s.transport.calls if 'entity_count' in sql])==1
    bundle=r.index.config['runtime_observations'];assert bundle['observations'][0]['metrics']['business_equivalence_verified'] is False
