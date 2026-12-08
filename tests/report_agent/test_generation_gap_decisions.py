"""Source-only model gap decisions survive decoding, without certifying facts."""
from copy import deepcopy

import pytest

from report_agent.agents.base import RetryableGenerationError
from report_agent.agents.codecs import MONOLITHIC_PROPOSAL_CODEC, SQL_CANDIDATE_CODEC
from report_agent.agents.codex_exec import CodexRuntimeResult
from report_agent.agents.codex_stage import CodexStageAgent, RetryingStageAgent
from report_agent.domain.artifacts import ModelUsage, SQLCandidate
from report_agent.evidence.generation_gaps import GenerationEvidenceGap, generation_gap


def proposal(sql=''):
    return {
        'report_spec': {'report_id':'r', 'source_mode':'migration', 'target_system':'U9',
                        'request_text':'purchase report', 'source_report_id':'source:1', 'version':1},
        'query_plan': {'report_id':'r','steps':[], 'schema_refs':[], 'mapping_evidence_refs':[],
                       'identifier_hypotheses':[], 'version':1},
        'sql_candidate': {'report_id':'r','sql':sql,'dialect':'tsql','assumptions':[], 'version':1},
        'review_evidence': {'report_id':'r','verdict':'blocked','checks':[], 'execution_refs':[],
                            'notes':['Purchase-order header and line path are missing from evidence.'], 'version':1},
        'decision_trace': {'report_id':'r','claims':[{'stage':'monolithic',
            'claim':'Supplier relationship has not been verified; no join can be established.',
            'evidence_refs':['schema:u9:table:dbo.master'], 'severity':'warning'}], 'version':1},
    }


class Client:
    def __init__(self, values): self.values=iter(values);self.calls=[]
    def invoke(self, stage, instructions, payload, schema):
        self.calls.append(payload)
        return CodexRuntimeResult(next(self.values), ModelUsage(stage,11,7,'model'), 'thread')


def test_empty_sql_decode_preserves_substantive_source_only_gaps_and_usage():
    raw=proposal();client=Client([raw])
    stage=RetryingStageAgent(CodexStageAgent('monolithic','generate',MONOLITHIC_PROPOSAL_CODEC,client),0)
    with pytest.raises(GenerationEvidenceGap) as caught:stage.run({'source':'only'})
    error=caught.value;gap=generation_gap(error,source={'dataset_name':'ds','source_sql_sha256':'a'*64})
    assert isinstance(error, RetryableGenerationError)
    assert gap['rejected_artifact']==raw==error.last_rejected_artifact
    assert gap['decision_trace']==raw['decision_trace']
    assert {c['code'] for c in gap['conditions']} >= {'population_evidence_missing','relation_evidence_missing'}
    assert gap['sql_present'] is False and gap['business_approved'] is False
    assert gap['usage_complete'] is True and sum(u['input_tokens']+u['output_tokens'] for u in gap['usages'])==18
    assert 'sql must be non-empty' not in str(error)


def test_completed_sql_explicit_guess_remains_a_review_signal_without_sql_changes():
    candidate=SQLCandidate('r','SELECT TOP (1) ID FROM dbo.Purchase',assumptions=(
        'Assumed that Status=2 means approved; status semantics are unverified.',))
    gap=generation_gap(output=candidate)
    assert gap['sql_present'] and gap['rejected_artifact']['sql']==candidate.sql
    assert {c['code'] for c in gap['conditions']}=={'status_semantics_unverified'}
    assert all(c['requires_measurement'] and c['business_approved'] is False for c in gap['conditions'])
    assert candidate.sql=='SELECT TOP (1) ID FROM dbo.Purchase'


@pytest.mark.parametrize('message,code',[
    ('缺少采购订单头表及行表证据，不能生成SQL。','population_evidence_missing'),
    ('供应商关联关系未经验证。','relation_evidence_missing'),
    ('The date predicate has not been verified.','predicate_evidence_missing'),
    ('Currency mapping is unknown.','mapping_evidence_missing'),
])
def test_bilingual_explicit_uncertainty_codes(message,code):
    raw=proposal('SELECT TOP (1) ID FROM dbo.Purchase');raw['review_evidence']['notes']=[message];raw['decision_trace']['claims']=[]
    assert code in {c['code'] for c in generation_gap(output=raw)['conditions']}


def test_positive_schema_or_join_claim_is_not_a_missing_evidence_decision():
    raw=proposal('SELECT TOP (1) ID FROM dbo.Purchase');raw['review_evidence'].update(verdict='pass',notes=['Status and join columns are in the measured schema.'])
    raw['decision_trace']['claims']=[{'stage':'monolithic','claim':'Purchase header has an ID field.', 'evidence_refs':['schema:u9:table:dbo.Purchase'],'severity':'info'}]
    assert generation_gap(output=raw)['conditions']==[]


def test_raw_exception_message_is_not_evidence_and_is_never_forwarded():
    secret='password=never-forward-this'
    result=generation_gap(ValueError(secret),source={'password':secret,'dataset_name':'ds'})
    assert secret not in repr(result) and result['conditions']==[]
    assert result['error_type']=='ValueError'


def test_unexplained_empty_sql_does_not_invent_missing_population():
    raw={'report_id':'r','sql':'','dialect':'tsql','assumptions':[], 'version':1}
    with pytest.raises(RetryableGenerationError) as caught:
        CodexStageAgent('worker','generate',SQL_CANDIDATE_CODEC,Client([raw])).run({})
    assert not isinstance(caught.value,GenerationEvidenceGap)
    assert not generation_gap(caught.value)['conditions']


def test_normal_validator_rejection_keeps_original_error_and_artifact():
    raw={'report_id':'r','sql':'SELECT a.dyear FROM dbo.t a','dialect':'tsql','assumptions':[], 'version':1}
    def reject(*args):raise ValueError('column is outside catalog')
    with pytest.raises(RetryableGenerationError) as caught:
        CodexStageAgent('worker','generate',SQL_CANDIDATE_CODEC,Client([raw]),output_validator=reject).run({})
    assert not isinstance(caught.value,GenerationEvidenceGap)
    assert caught.value.validation_error=='column is outside catalog'
    assert caught.value.artifact.sql==raw['sql']


def test_multiple_failed_model_attempts_keep_trace_and_exact_accounting():
    raw=proposal();stage=RetryingStageAgent(CodexStageAgent('monolithic','generate',MONOLITHIC_PROPOSAL_CODEC,Client([raw,raw])),1)
    with pytest.raises(GenerationEvidenceGap) as caught:stage.run({})
    gap=generation_gap(caught.value)
    assert sum(u['input_tokens']+u['output_tokens'] for u in gap['usages'])==36
    assert gap['rejected_artifact']==raw and caught.value.attempts==2


def test_original_structured_fields_are_not_rewritten_or_mutated():
    raw=proposal();before=deepcopy(raw);error=RetryableGenerationError('generic',artifact=raw)
    gap=generation_gap(error);gap['decision_trace']['claims'][0]['claim']='mutated'
    assert raw==before


@pytest.mark.parametrize('message',[
    'No missing fields or unknown table names remain.',
    'The supplier join was not assumed or guessed.',
    '没有缺失字段，所有映射均有证据。',
])
def test_negated_gaps_do_not_create_spurious_feedback(message):
    candidate=SQLCandidate('r','SELECT TOP (1) ID FROM dbo.Purchase',assumptions=(message,))
    assert generation_gap(output=candidate)['conditions']==[]


def test_audit_retains_structured_gap_without_replacing_raw_output(tmp_path):
    import json
    from types import SimpleNamespace
    raw=proposal();client=Client([raw]);client.config=SimpleNamespace(audit_directory=tmp_path)
    with pytest.raises(GenerationEvidenceGap):
        CodexStageAgent('monolithic','generate',MONOLITHIC_PROPOSAL_CODEC,client).run({})
    event=json.loads(next((tmp_path/'attempts').glob('*.json')).read_text())
    assert event['structured_output']==raw
    assert event['gap_decision']['decision_trace']==raw['decision_trace']
    assert event['status']=='decode_rejected' and event['gap_decision']['conditions']


def test_evidence_gap_does_not_disable_safe_output_rejection_recovery():
    from report_agent.reporting.partial_delivery import recover_safe_rejected_sql
    raw={'report_id':'r','sql':'SELECT TOP (1) t.ID AS ID FROM dbo.t t','dialect':'tsql',
         'assumptions':['Supplier relationship is unverified.'], 'version':1}
    def reject(*args):raise ValueError('missing source output columns: total')
    with pytest.raises(GenerationEvidenceGap) as caught:
        RetryingStageAgent(CodexStageAgent('worker','generate',SQL_CANDIDATE_CODEC,Client([raw]),output_validator=reject),0).run({})
    error=caught.value
    refs=['schema:u9:table:dbo.t','schema:u9:column:dbo.t.ID']
    assert recover_safe_rejected_sql(error,refs,{'max_rows':1})==raw['sql']
    assert error.rejected_artifact==raw
    assert generation_gap(error)['rejected_artifact']==raw


def test_low_confidence_structured_hypothesis_requests_measured_relation():
    raw=proposal('SELECT TOP (1) ID FROM dbo.Purchase');raw['review_evidence'].update(verdict='pass',notes=[]);raw['decision_trace']['claims']=[]
    raw['query_plan']['identifier_hypotheses']=[{'identifier_kind':'column','physical_identifier':'dbo.Purchase.Supplier',
        'evidence_refs':['schema:u9:column:dbo.Purchase.Supplier'],'role':'join_key','confidence':'low',
        'rationale':'Name similarity suggests this supplier key.','failure_impact':'Could change document population.'}]
    gap=generation_gap(output=raw)
    assert len(gap['conditions'])==1
    assert gap['conditions'][0]['code']=='relation_evidence_unverified_hypothesis'
    assert gap['conditions'][0]['evidence_refs']==['schema:u9:column:dbo.Purchase.Supplier']


def test_low_confidence_already_measured_hypothesis_does_not_invent_new_gap():
    raw=proposal('SELECT TOP (1) ID FROM dbo.Purchase');raw['review_evidence'].update(verdict='pass',notes=[]);raw['decision_trace']['claims']=[]
    raw['query_plan']['identifier_hypotheses']=[{'identifier_kind':'column','physical_identifier':'dbo.Purchase.Supplier',
        'evidence_refs':['schema:u9:column:dbo.Purchase.Supplier'],'role':'join_key','confidence':'low',
        'rationale':'Measured readonly-probe coverage is partial, not business approval.','failure_impact':'Partial coverage is retained.'}]
    assert generation_gap(output=raw)['conditions']==[]


@pytest.mark.parametrize('message,category',[
    ('missing source output columns: amount','output_contract'),
    ('sql must be a non-empty string','empty_sql'),
    ('only SELECT or WITH queries are allowed','readonly_statement_kind'),
    ('SQL comments require an AST safety validator','comments_ast_safety'),
    ('missing source parameter references: @start','parameter_contract'),
    ('an unfamiliar validator condition','unknown_validator_rejection'),
    ('column is not authorized for captured table','physical_identifier'),
    ('report identity drift','identity_context'),
    ('object keys mismatch; missing=[sql], extra=[]','codec_schema'),
])
def test_explicit_validator_failure_is_separate_from_model_conditions(message,category):
    from report_agent.evidence.generation_gaps import validator_failure
    error=RetryableGenerationError('arbitrary runtime wrapper must not be classified',artifact=proposal(),validation_error=message)
    gap=generation_gap(error)
    assert gap['validation_error']==message
    assert gap['validator_failure']==validator_failure(message)
    assert gap['validator_failure']['category']==category
    assert gap['validator_failure']['validation_error']==message
    assert {c['code'] for c in gap['conditions']} >= {'population_evidence_missing','relation_evidence_missing'}
    assert gap['validator_failure']['model_capacity_established'] is False


def test_accepted_or_unspecified_runtime_error_has_no_validator_failure():
    raw=proposal('SELECT TOP (1) ID FROM dbo.Purchase')
    assert generation_gap(output=raw)['validator_failure'] is None
    gap=generation_gap(ValueError('password=must-never-classify-or-forward'))
    assert gap['validation_error'] is None and gap['validator_failure'] is None
    assert 'password=' not in repr(gap)


def test_empty_sql_decode_retains_original_validator_error_separately():
    with pytest.raises(GenerationEvidenceGap) as caught:
        CodexStageAgent('monolithic','generate',MONOLITHIC_PROPOSAL_CODEC,Client([proposal()])).run({})
    gap=generation_gap(caught.value)
    assert gap['validator_failure']['category']=='empty_sql'
    assert gap['validation_error']=='sql must be a non-empty string'
    assert gap['rejected_artifact']==proposal()


def test_stage_attempt_public_validator_provenance_preserves_raw_message(tmp_path):
    import json
    from types import SimpleNamespace
    raw=proposal();client=Client([raw]);client.config=SimpleNamespace(audit_directory=tmp_path)
    with pytest.raises(GenerationEvidenceGap):
        CodexStageAgent('monolithic','generate',MONOLITHIC_PROPOSAL_CODEC,client).run({})
    event=json.loads(next((tmp_path/'attempts').glob('*.json')).read_text())
    assert event['validator_failure']['category']=='empty_sql'
    assert event['validator_failure']['validation_error']==event['validation_error']
    assert event['structured_output']==raw and event['gap_decision']['conditions']


def test_accepted_stage_audit_has_no_validator_failure(tmp_path):
    import json
    from types import SimpleNamespace
    raw={'report_id':'r','sql':'SELECT TOP (1) ID FROM dbo.t','dialect':'tsql','assumptions':[], 'version':1}
    client=Client([raw]);client.config=SimpleNamespace(audit_directory=tmp_path)
    CodexStageAgent('worker','generate',SQL_CANDIDATE_CODEC,client).run({})
    event=json.loads(next((tmp_path/'attempts').glob('*.json')).read_text())
    assert event['status']=='accepted' and event['validator_failure'] is None
    assert event['validation_error']=='' and event['structured_output']==raw
