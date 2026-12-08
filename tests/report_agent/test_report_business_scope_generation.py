import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace as N
from unittest.mock import patch

import pytest
import sqlglot

from report_agent.agents.base import RetryableGenerationError
from report_agent.agents.codecs import SQL_CANDIDATE_CODEC
from report_agent.agents.prompts import WORKER_PROMPT,MONOLITHIC_PROMPT,prompt_for_query_scope
from report_agent.execution.report_query_scope import REPORT_SCOPE_MODE,LEGACY_SCOPE_MODE
from report_agent.execution.safety import UnsafeQueryError
from report_agent.ingestion.finereport_xml import parse_finereport_xml
from report_agent.evidence.index import NormalizedEvidenceIndex,EvidenceRecord
from report_agent.migration.generation_job import generate_report
from report_agent.orchestration.codex_factory import CodexAgentContext,CodexVariantFactory
from report_agent.reporting.finereport_parameters import compile_finereport_query

REFS=('schema:u9:table:dbo.new_items','schema:u9:column:dbo.new_items.code')
SQL='SELECT n.code AS code FROM dbo.new_items AS n ORDER BY n.code'


@dataclass
class Candidate:
    sql:str
    dialect:str='tsql'


@dataclass
class Review:
    verdict:str='needs_human'


@dataclass
class Bundle:
    sql_candidate:Candidate
    review_evidence:Review


def setup(tmp_path):
    raw=b'<WorkBook><TableDataMap><TableData name="detail"><Connection class="com.fr.data.impl.NameDatabaseConnection"><DatabaseName>U8</DatabaseName></Connection><Parameters><Parameter name="saved"/></Parameters><Query>SELECT code AS code FROM dbo.old_items</Query></TableData></TableDataMap><Report name="original"><Cell dsName="detail" columnName="code"/></Report></WorkBook>'
    (tmp_path/'source.cpt').write_bytes(raw)
    index=NormalizedEvidenceIndex(1,tuple(EvidenceRecord(ref,'u9','new_items' if i==0 else 'code','items','' if i==0 else REFS[0],('items','code'),(),'fixture') for i,ref in enumerate(REFS)),{'u9':'fixture'},{})
    index.save(tmp_path/'index.json')
    job={'report_id':'scope','source_cpt':'source.cpt','source_sha256':hashlib.sha256(raw).hexdigest(),
         'evidence_index':'index.json','output':'run','target_connection':'U9','codex_home':str(tmp_path/'auth'),
         'architecture':'monolithic_c','preparation':'planner_direct','model':'synthetic','reasoning':'medium',
         'max_rows':20,'retrieval_budget':20,'query_scope_mode':REPORT_SCOPE_MODE}
    path=tmp_path/'job.json';path.write_text(json.dumps(job))
    return path,job


def fake_result(sql):
    return N(bundle=Bundle(Candidate(sql),Review()),total_tokens=12,usage_complete=True,usages=(),retries=0)


def test_factory_validation_accepts_opt_in_report_but_keeps_default_gate():
    plan=N(schema_refs=REFS,identifier_hypotheses=())
    context=CodexAgentContext('scope','migration','U9',query_scope_mode=REPORT_SCOPE_MODE)
    CodexVariantFactory(None,context)._validate_candidate(Candidate(SQL),plan)
    ordinary=CodexAgentContext('scope','migration','U9')
    with pytest.raises(UnsafeQueryError):CodexVariantFactory(None,ordinary)._validate_candidate(Candidate(SQL),plan)


def test_model_instructions_and_contract_explicitly_separate_preview_budget():
    context=CodexAgentContext('scope','migration','U9',max_rows=20,query_scope_mode=REPORT_SCOPE_MODE)
    agent=CodexVariantFactory(None,context)._agent('worker',WORKER_PROMPT,SQL_CANDIDATE_CODEC).agent
    assert 'outer SELECT TOP no greater' not in agent.instructions
    assert 'Do not add\nTOP solely' in agent.instructions
    assert agent.context['generation_contract']['row_budget_scope']['probe_max_rows']==20
    assert agent.context['row_budget_scope']['authored_outer_top_required'] is False
    assert 'unbounded queries remain forbidden' not in agent.context['validation_contract']
    assert 'Output source_refs must include physical schema references' in agent.context['validation_contract']
    mono=prompt_for_query_scope(MONOLITHIC_PROMPT,REPORT_SCOPE_MODE)
    assert 'produce a non-empty bounded SELECT TOP' not in mono
    assert prompt_for_query_scope(WORKER_PROMPT,LEGACY_SCOPE_MODE)==WORKER_PROMPT


def test_parameter_compilation_preserves_unbounded_body_and_authored_top():
    sql=SQL.replace(' ORDER BY',' WHERE n.code=@code ORDER BY')
    compiled=compile_finereport_query(sql,REFS,20,query_scope_mode=REPORT_SCOPE_MODE)
    assert compiled.endswith(sql) and 'DECLARE @code ' in compiled
    limited=sql.replace('SELECT ','SELECT TOP (9000) ',1)
    assert compile_finereport_query(limited,REFS,20,query_scope_mode=REPORT_SCOPE_MODE).endswith(limited)


def test_formal_job_assembles_and_delivers_unbounded_report_unchanged(tmp_path):
    path,job=setup(tmp_path)
    with patch('report_agent.migration.generation_job.CodexVariantFactory') as factory:
        factory.return_value.build.return_value.run.return_value=fake_result(SQL)
        result=generate_report(path,live=True)
    assert result['candidate_generated'] is True and result['report_delivered'] is True
    assert result['query_scope_mode']==REPORT_SCOPE_MODE
    assert factory.call_args.args[1].query_scope_mode==REPORT_SCOPE_MODE
    source=parse_finereport_xml((tmp_path/'source.cpt').read_bytes())
    for file in [tmp_path/'run/candidate.cpt',Path(result['delivery_file'])]:
        root=parse_finereport_xml(file.read_bytes())
        assert root.findtext('./TableDataMap/TableData/Query')==SQL
        assert root.find('./Report').get('name')=='original'
        assert root.find('./TableDataMap/TableData/Parameters/Parameter').get('name')=='saved'
    assert result['database_accessed'] is False and result['human_approved'] is False


def test_pending_field_recovery_does_not_truncate_report_population(tmp_path):
    path,job=setup(tmp_path)
    raw=(tmp_path/'source.cpt').read_bytes().replace(b'code AS code FROM',b'code AS code, code AS Missing FROM')
    (tmp_path/'source.cpt').write_bytes(raw);job['source_sha256']=hashlib.sha256(raw).hexdigest();path.write_text(json.dumps(job))
    error=RetryableGenerationError('missing output',artifact=Bundle(Candidate(SQL),Review()),
        validation_error='missing source output columns: missing')
    with patch('report_agent.migration.generation_job.CodexVariantFactory') as factory:
        factory.return_value.build.return_value.run.side_effect=error
        result=generate_report(path,live=True)
    root=parse_finereport_xml(Path(result['delivery_file']).read_bytes())
    query=root.findtext('./TableDataMap/TableData/Query')
    tree=sqlglot.parse_one(query,read='tsql')
    assert tree.args.get('limit') is None and tree.args['order'] is not None
    assert 'dbo.new_items' in query and 'CAST(NULL AS NVARCHAR(MAX))' in query.upper()
    status=json.loads((tmp_path/'run/delivery-status.json').read_text())
    assert status['datasets'][0]['pending_output_fields']==['Missing']
    assert status['datasets'][0]['business_approved'] is False


def test_scope_mode_change_cannot_resume_old_checkpoint(tmp_path):
    path,job=setup(tmp_path)
    with patch('report_agent.migration.generation_job.CodexVariantFactory') as factory:
        factory.return_value.build.return_value.run.return_value=fake_result(SQL)
        generate_report(path,live=True)
    job['query_scope_mode']=LEGACY_SCOPE_MODE;path.write_text(json.dumps(job))
    with pytest.raises(ValueError,match='input hash'):generate_report(path,live=True,resume=True)


@pytest.mark.parametrize('sql',[
    'SELECT 1 AS code FROM dbo.new_items',
    'SELECT code AS code FROM dbo.new_items WHERE 1=0'])
def test_report_opt_in_keeps_substantive_and_empty_placeholder_rejection(sql):
    factory=CodexVariantFactory(None,CodexAgentContext('scope','migration','U9',query_scope_mode=REPORT_SCOPE_MODE))
    with pytest.raises(UnsafeQueryError):factory._validate_candidate(Candidate(sql),N(schema_refs=REFS,identifier_hypotheses=()))


def test_partial_interface_keeps_authored_business_top_and_full_order():
    from report_agent.reporting.partial_delivery import complete_pending_interface
    sql=SQL.replace('SELECT ','SELECT TOP (9000) ',1)
    amended,missing,renamed=complete_pending_interface(sql,['code','Pending'],20,query_scope_mode=REPORT_SCOPE_MODE)
    tree=sqlglot.parse_one(amended,read='tsql')
    assert int(tree.args['limit'].expression.this)==9000
    assert tree.args['order'] is not None and tree.find(sqlglot.exp.Subquery) is None
    assert missing==['Pending'] and renamed==[]


def test_catalog_job_propagates_explicit_scope_without_evaluator_inputs(tmp_path):
    from report_agent.evaluation.catalog_batch import run_batch
    from report_agent.evaluation.result_job import write,read,digest
    source=tmp_path/'source.cpt'
    source.write_text('<WorkBook><TableDataMap><TableData name="d"><Query>SELECT code FROM old_items</Query></TableData></TableDataMap></WorkBook>')
    path=tmp_path/'batch.json'
    write(path,{'output':str(tmp_path/'batch-run'),'transport_config':'private-transport.json',
        'runtime':{'query_scope_mode':REPORT_SCOPE_MODE},'cases':[{'case_id':'one','name':'original',
            'source_cpt':str(source),'source_sha256':digest(source),'evaluation_job':'DO-NOT-READ-EVALUATOR'}]})
    class Offline:
        def preflight(self):raise OSError('unavailable')
        def close(self):pass
    seen=[]
    def generator(path,live):
        seen.append(read(path));return {'state':'pending'}
    run_batch(path,phase='generate',transport_factory=lambda _:Offline(),generator=generator)
    assert seen[0]['query_scope_mode']==REPORT_SCOPE_MODE
    assert 'evaluation_job' not in seen[0]
    assert 'DO-NOT-READ-EVALUATOR' not in json.dumps(seen[0])


def test_pending_alias_case_change_updates_only_direct_output_order_alias():
    from report_agent.reporting.partial_delivery import complete_pending_interface
    sql='SELECT n.code AS Label FROM dbo.new_items n ORDER BY Label DESC, n.code ASC, 1'
    amended,missing,renamed=complete_pending_interface(sql,['label','Pending'],20,query_scope_mode=REPORT_SCOPE_MODE)
    tree=sqlglot.parse_one(amended,read='tsql');order=tree.args['order'].expressions
    assert order[0].this.name=='label' and order[0].args['desc'] is True
    assert order[1].this.table=='n' and order[1].this.name=='code'
    assert order[2].this.this=='1'
    assert tree.args.get('limit') is None and missing==['Pending']
    assert renamed==[{'from':'Label','to':'label'}]


def test_report_factory_and_compiler_preserve_business_parameter_top():
    sql='SELECT TOP (@num) n.code AS code FROM dbo.new_items n ORDER BY n.code'
    context=CodexAgentContext('scope','migration','U9',max_rows=2,query_scope_mode=REPORT_SCOPE_MODE,
        private_source={'source_sql':'SELECT TOP (@num) code AS code FROM old_items','source_parameters':['num']})
    CodexVariantFactory(None,context)._validate_candidate(Candidate(sql),N(schema_refs=REFS,identifier_hypotheses=()))
    compiled=compile_finereport_query(sql,REFS,2,query_scope_mode=REPORT_SCOPE_MODE)
    assert compiled.endswith(sql) and 'DECLARE @num bigint' in compiled


def test_report_factory_preserves_fully_authorized_scalar_subquery_top():
    sql='SELECT TOP ((SELECT MAX(s.code) FROM dbo.new_items s)) n.code AS code FROM dbo.new_items n ORDER BY n.code'
    factory=CodexVariantFactory(None,CodexAgentContext('scope','migration','U9',max_rows=2,query_scope_mode=REPORT_SCOPE_MODE))
    factory._validate_candidate(Candidate(sql),N(schema_refs=REFS,identifier_hypotheses=()))
    assert compile_finereport_query(sql,REFS,2,query_scope_mode=REPORT_SCOPE_MODE)==sql


@pytest.mark.parametrize('relation',[
    'SELECT MAX(s.secret) FROM dbo.new_items s',
    'SELECT MAX(s.code) FROM other.new_items s',
    'SELECT MAX(s.code) FROM dbo.unknown_items s'])
def test_substantive_copy_cannot_hide_unauthorized_top_subquery_reads(relation):
    sql='SELECT TOP (('+relation+')) n.code AS code FROM dbo.new_items n'
    factory=CodexVariantFactory(None,CodexAgentContext('scope','migration','U9',max_rows=2,query_scope_mode=REPORT_SCOPE_MODE))
    with pytest.raises(UnsafeQueryError):
        factory._validate_candidate(Candidate(sql),N(schema_refs=REFS,identifier_hypotheses=()))


@pytest.mark.parametrize('top,ordering',[
    ('TOP (50) PERCENT',''),
    ('TOP (20) WITH TIES',' ORDER BY n.code')])
def test_authored_top_options_cannot_disguise_constant_only_report(top,ordering):
    sql='SELECT '+top+' 1 AS code FROM dbo.new_items n'+ordering
    factory=CodexVariantFactory(None,CodexAgentContext('scope','migration','U9',max_rows=2,query_scope_mode=REPORT_SCOPE_MODE))
    with pytest.raises(UnsafeQueryError,match='constant-only'):
        factory._validate_candidate(Candidate(sql),N(schema_refs=REFS,identifier_hypotheses=()))


@pytest.mark.parametrize('top,ordering',[
    ('TOP (50) PERCENT',''),
    ('TOP (20) WITH TIES',' ORDER BY n.code')])
def test_physical_business_top_options_are_preserved_in_report_artifact(top,ordering):
    sql='SELECT '+top+' n.code AS code FROM dbo.new_items n'+ordering
    factory=CodexVariantFactory(None,CodexAgentContext('scope','migration','U9',max_rows=2,query_scope_mode=REPORT_SCOPE_MODE))
    factory._validate_candidate(Candidate(sql),N(schema_refs=REFS,identifier_hypotheses=()))
    assert compile_finereport_query(sql,REFS,2,query_scope_mode=REPORT_SCOPE_MODE)==sql


@pytest.mark.parametrize('top',['TOP (0)','TOP (0) PERCENT','TOP (-1)','TOP (0.0)'])
def test_known_nonpositive_literal_top_cannot_be_a_generated_business_report(top):
    sql='SELECT '+top+' n.code AS code FROM dbo.new_items n'
    factory=CodexVariantFactory(None,CodexAgentContext('scope','migration','U9',max_rows=2,query_scope_mode=REPORT_SCOPE_MODE))
    with pytest.raises(UnsafeQueryError,match='empty result'):
        factory._validate_candidate(Candidate(sql),N(schema_refs=REFS,identifier_hypotheses=()))
    with pytest.raises(UnsafeQueryError,match='empty result'):
        compile_finereport_query(sql,REFS,2,query_scope_mode=REPORT_SCOPE_MODE)


def test_formal_report_job_delivers_pending_instead_of_top_zero_generation_success(tmp_path):
    path,job=setup(tmp_path)
    with patch('report_agent.migration.generation_job.CodexVariantFactory') as factory:
        factory.return_value.build.return_value.run.return_value=fake_result('SELECT TOP (0) code AS code FROM dbo.new_items')
        result=generate_report(path,live=True)
    assert result['candidate_generated'] is False and result['report_delivered'] is True
    assert result['state']=='generation_blocked'
    assert result['delivery_state']=='partial_with_pending'
    assert not (tmp_path/'run/candidate.cpt').exists()
    status=json.loads((tmp_path/'run/delivery-status.json').read_text())
    assert status['datasets'][0]['placeholder_query'] is True
    assert status['datasets'][0]['business_approved'] is False
