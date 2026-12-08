"""Known model accounting is independent of report implementation success."""
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace as N
from unittest.mock import patch
import hashlib,json
import pytest

from report_agent.agents.base import RetryableGenerationError,DeterministicHardFailure
from report_agent.domain.artifacts import ModelUsage
from report_agent.evidence.index import EvidenceRecord,NormalizedEvidenceIndex
from report_agent.evidence.models import EvidencePack
from report_agent.migration.generation_job import generate_report

@dataclass
class SQL:
    sql:str
    assumptions:tuple=()
@dataclass
class Review:
    verdict:str='needs_human'
@dataclass
class Bundle:
    sql_candidate:SQL
    review_evidence:Review

@pytest.fixture
def job(tmp_path):
    raw=b'<WorkBook><TableDataMap><TableData name="detail"><Connection class="com.fr.data.impl.NameDatabaseConnection"><DatabaseName>U8</DatabaseName></Connection><Query>SELECT TOP 10 code AS code,label AS label FROM dbo.old_items</Query></TableData></TableDataMap><Report name="page"/></WorkBook>'
    (tmp_path/'source.cpt').write_bytes(raw)
    refs=['schema:u9:table:dbo.new_items','schema:u9:column:dbo.new_items.code','schema:u9:column:dbo.new_items.label']
    index=NormalizedEvidenceIndex(1,tuple(EvidenceRecord(ref,'u9','new_items' if i==0 else ['code','label'][i-1],'items','' if i==0 else refs[0],('items','code'),(),'synthetic') for i,ref in enumerate(refs)),{'u9':'synthetic'},{})
    index.save(tmp_path/'evidence.json')
    config={'report_id':'usage-accounting','source_cpt':'source.cpt','source_sha256':hashlib.sha256(raw).hexdigest(),
        'evidence_index':'evidence.json','output':'run','target_connection':'TARGET_READONLY','codex_home':str(tmp_path/'auth'),
        'architecture':'monolithic_c','preparation':'planner_direct','model':'gpt-6.1-sol','reasoning':'medium',
        'max_rows':10,'retrieval_budget':40,'table_budget':20,'max_schema_records':5000,'retry_budget':0}
    path=tmp_path/'job.json';path.write_text(json.dumps(config));return path,config

def model_result(*,usage_complete=True,verdict='needs_human'):
    usage=ModelUsage('monolithic',3,4)
    return N(bundle=Bundle(SQL('SELECT TOP 10 code AS code,label AS label FROM dbo.new_items'),Review(verdict)),
             total_tokens=7,usages=(usage,),usage_complete=usage_complete)

def rejection(known=True):
    return RetryableGenerationError('source interface incomplete',usage=ModelUsage('monolithic',3,4) if known else None,
        artifact=Bundle(SQL('SELECT TOP 10 code AS code FROM dbo.new_items'),Review()),
        validation_error='missing source output columns: label')

def test_known_rejected_model_usage_remains_complete_despite_partial_delivery(job):
    path,_=job
    with patch('report_agent.migration.generation_job.CodexVariantFactory') as factory:
        factory.return_value.build.return_value.run.side_effect=rejection()
        result=generate_report(path,live=True)
    assert result['report_delivered'] and result['candidate_generated'] is False
    assert result['missing_dataset_ids'] and result['generation_tokens']==7
    assert result['usage_complete'] is True
    assert result['all_business_data_implemented'] is False


def test_unknown_rejected_model_usage_stays_incomplete(job):
    path,_=job
    with patch('report_agent.migration.generation_job.CodexVariantFactory') as factory:
        factory.return_value.build.return_value.run.side_effect=rejection(False)
        result=generate_report(path,live=True)
    assert result['report_delivered'] and result['usage_complete'] is False
    assert result['generation_tokens']==0  # Known subtotal only; false flag preserves the unknown call.


def test_successful_sql_does_not_hide_unknown_model_usage(job):
    path,_=job
    with patch('report_agent.migration.generation_job.CodexVariantFactory') as factory:
        factory.return_value.build.return_value.run.return_value=model_result(usage_complete=False)
        result=generate_report(path,live=True)
    assert result['candidate_generated'] and result['usage_complete'] is False
    assert result['generation_tokens']==7


def test_review_blocked_known_call_is_still_fully_accounted(job):
    path,_=job
    with patch('report_agent.migration.generation_job.CodexVariantFactory') as factory:
        factory.return_value.build.return_value.run.return_value=model_result(verdict='blocked')
        result=generate_report(path,live=True)
    assert result['report_delivered'] and not result['candidate_generated']
    assert result['generation_tokens']==7 and result['usage_complete'] is True

@pytest.mark.parametrize('preparation_complete',[False,True])
def test_preparation_usage_flag_survives_known_generation_rejection(job,preparation_complete):
    path,config=job;config['preparation']='expert';path.write_text(json.dumps(config))
    usage=ModelUsage('data_expert',2,3)
    def prepared(mode,candidates,request):
        return N(pack=EvidencePack.for_planner_direct(candidates),total_tokens=5,usages=(usage,),usage_complete=preparation_complete)
    with patch('report_agent.migration.generation_job.build_codex_data_expert',return_value=N()),\
         patch('report_agent.migration.generation_job.EvidencePreparationService.prepare_candidates',side_effect=prepared),\
         patch('report_agent.migration.generation_job.CodexVariantFactory') as factory:
        factory.return_value.build.return_value.run.side_effect=rejection()
        result=generate_report(path,live=True)
    assert result['report_delivered'] and result['generation_tokens']==7 and result['preparation_tokens']==5
    assert result['usage_complete'] is preparation_complete

@pytest.mark.parametrize('known',[False,True])
def test_preparation_failure_preserves_known_or_unknown_call_accounting(job,known):
    path,config=job;config['preparation']='expert';path.write_text(json.dumps(config))
    error=DeterministicHardFailure('preparation rejected',usage=ModelUsage('data_expert',2,3) if known else None)
    with patch('report_agent.migration.generation_job.build_codex_data_expert',return_value=N()),\
         patch('report_agent.migration.generation_job.EvidencePreparationService.prepare_candidates',side_effect=error),\
         patch('report_agent.migration.generation_job.CodexVariantFactory') as factory:
        result=generate_report(path,live=True)
    factory.assert_not_called()
    assert result['report_delivered'] and result['usage_complete'] is known
    assert result['generation_tokens']+result['preparation_tokens']==(5 if known else 0)
