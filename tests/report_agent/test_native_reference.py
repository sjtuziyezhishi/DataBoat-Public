from copy import deepcopy
import pytest

from report_agent.evaluation import native_reference as n
from report_agent.evaluation.native_batch_compile import apply_measured_clock, compile_native_bound_batch


CLOCK={'clock_policy':'shared_evaluator_anchor','local_datetime':'2026-11-12T08:09:10.123'}


def test_explicit_shared_clock_preserves_strings_and_every_other_source_byte():
    sql="SELECT GETDATE() AS x, CURRENT_TIMESTAMP AS y, 'GETDATE()' AS text -- GETDATE()"
    replacement="CONVERT(datetime,N'2026-11-12T08:09:10.123',126)"
    assert apply_measured_clock(sql,CLOCK)==f"SELECT {replacement} AS x, {replacement} AS y, 'GETDATE()' AS text -- GETDATE()"
    assert apply_measured_clock(sql,None)==sql


@pytest.mark.parametrize('clock',[{}, {'clock_policy':'shared_evaluator_anchor','local_datetime':'2026-02-30T00:00:00'},
    {**CLOCK,'unexpected':True},{**CLOCK,'local_datetime':"2026-11-12';EXEC x"}])
def test_invalid_clock_fails_closed(clock):
    with pytest.raises(ValueError):apply_measured_clock('SELECT GETDATE()',clock)


@pytest.mark.parametrize('sql',['SELECT SYSDATETIME()','SELECT GETUTCDATE()','SELECT SYSUTCDATETIME()'])
def test_unsupported_clock_families_are_not_silently_misinterpreted(sql):
    with pytest.raises(ValueError):apply_measured_clock(sql,CLOCK)


def test_native_compiler_retains_original_dynamic_text_guard_with_shared_clock():
    import hashlib
    sha=lambda value:hashlib.sha256(value.encode()).hexdigest()
    text='INSERT INTO tempdb..h SELECT GETDATE() AS stamp'
    source="DECLARE @sql nvarchar(max); CREATE TABLE tempdb..h(stamp datetime2(3)); SET @sql=N'"+text+"'; EXEC(@sql); SELECT stamp FROM tempdb..h"
    capture={'statement_sha256':sha('EXEC(@sql)'),'text':text,'text_sha256':sha(text)}
    plan=compile_native_bound_batch(source,parameters={},input_tables=['source'],
        object_bindings={'tempdb..h':'work.h'},captures=[capture],clock_context=CLOCK)
    assert "SET @sql=N'"+text+"'" in plan['sql']
    assert "CONVERT(datetime,N''2026-11-12T08:09:10.123'',126)" in plan['sql']
    assert text.encode('utf-16le').hex() in plan['sql']
    assert plan['source_sha256']==sha(source)


def fixture(monkeypatch):
    context={'target_id':'synthetic','data_version':'synthetic','parameters':{},'measured_execution':CLOCK}
    identity={'profile_id':'synthetic','database':'source','connected':True}
    semantic={'database_collation':'Chinese_PRC_CI_AS','compatibility_level':100,'session_language':'us_english','date_first':7,
        'options':{'date_format':'mdy','ansi_nulls':1}}
    evidence={'native_inputs_sha256':'inputs','native_program_sha256':'program','native_bindings_sha256':'bindings',
        'native_captures_content_sha256':'captures','native_semantic_context':semantic,'native_clock_context':CLOCK,
        'native_source_identity':identity,'native_source_endpoint':'synthetic-endpoint','native_source_database':'source',
        'native_result_sha256':'result'}
    before={**evidence,'native_started_at_utc':'2026-11-12T00:00:00+00:00','native_finished_at_utc':'2026-11-12T00:00:01+00:00'}
    after={**evidence,'native_started_at_utc':'2026-11-12T00:00:04+00:00','native_finished_at_utc':'2026-11-12T00:00:05+00:00'}
    table={'columns':[{'name':'x','type':'integer'}],'rows':[[1],[1],[2]]}
    ref={'artifact_role':'reference','cpt_sha256':'ref','context':context,'complete':True,'truncated':False,
        'comparison_authorized':False,'views':{'v':table}}
    candidate={**deepcopy(ref),'artifact_role':'candidate','cpt_sha256':'candidate'};candidate.pop('comparison_authorized')
    refafter={**deepcopy(ref),'artifact_role':'reference_after'}
    probe={'source_context':{'state':'measured','database_modified':False,'identity':identity,
        'context':{**{k:v for k,v in semantic.items() if k!='options'},'endpoint':'synthetic-endpoint','database_name':'source'}},
        'source_options':{'state':'measured','database_modified':False,'identity':identity,
            'context':{**semantic['options'],'endpoint':'synthetic-endpoint','database_name':'source'}}}
    candidate['measured_native_context']={'policy':'native_bound_batch_measured','clock_context':CLOCK,
        'before':probe,'after':deepcopy(probe),'started_at':'2026-11-12T00:00:02+00:00',
        'finished_at':'2026-11-12T00:00:03+00:00','cpt_sha256':'candidate','company_database_modified':False}
    monkeypatch.setattr(n,'_evidence',lambda receipt,key:before if receipt['artifact_role']=='reference' else after)
    args={'reference_sha':'ref','candidate_sha':'candidate','context':context,'views':[{'id':'v'}],'max_rows':10}
    return ref,candidate,refafter,before,after,args


def test_actual_bracket_derives_authorization_without_mutating_provisional_receipts(monkeypatch):
    ref,candidate,after,_,_,args=fixture(monkeypatch)
    authorized,authorized_after,certificate=n.finalize_native_reference_bracket(ref,candidate,after,**args)
    assert authorized['comparison_authorized'] is authorized_after['comparison_authorized'] is True
    assert ref['comparison_authorized'] is after['comparison_authorized'] is False
    assert certificate['multi_table_atomicity_verified'] is False
    assert certificate['historical_finereport_session_equivalence_verified'] is False


@pytest.mark.parametrize('change',[
    lambda ref,candidate,after,before,after_evidence:after_evidence.update(native_inputs_sha256='changed'),
    lambda ref,candidate,after,before,after_evidence:after['views']['v']['rows'].pop(),
    lambda ref,candidate,after,before,after_evidence:candidate['measured_native_context'].update(started_at='2026-11-11T00:00:00+00:00'),
    lambda ref,candidate,after,before,after_evidence:candidate['measured_native_context']['after']['source_context']['context'].update(date_first=1),
    lambda ref,candidate,after,before,after_evidence:candidate.update(cpt_sha256='wrong'),
    lambda ref,candidate,after,before,after_evidence:candidate['measured_native_context'].update(company_database_modified=True),
    lambda ref,candidate,after,before,after_evidence:candidate['measured_native_context'].update(clock_context=None),
])
def test_changed_or_missing_actual_evidence_never_authorizes(monkeypatch,change):
    ref,candidate,after,before,after_evidence,args=fixture(monkeypatch)
    change(ref,candidate,after,before,after_evidence)
    with pytest.raises(ValueError):n.finalize_native_reference_bracket(ref,candidate,after,**args)


def test_imported_true_flags_do_not_replace_actual_native_files():
    receipt={'execution_provenance':{'v':{'scratch_reference_replay':{'native_reference_provisional':True,
        'attempt_directory':'/no-such-actual-job','actual_job_sha256':'0'*64}}}}
    with pytest.raises(ValueError):n._evidence(receipt,'v')


def file_attempt(tmp_path):
    import hashlib,json
    save=lambda path,value:(path.write_text(json.dumps(value,ensure_ascii=False)),hashlib.sha256(path.read_bytes()).hexdigest())[1]
    query='SELECT id FROM dbo.source'
    cpt=tmp_path/'source.cpt';cpt.write_text('<WorkBook><TableDataMap><TableData name="ds"><Connection><DatabaseName>source</DatabaseName></Connection><Query>'+query+'</Query></TableData></TableDataMap></WorkBook>')
    cpt_sha=hashlib.sha256(cpt.read_bytes()).hexdigest()
    identity={'database':'source','profile_id':'synthetic','identity_mode':'strict_reader'}
    ctx={'state':'measured','database_modified':False,'identity':identity,'context':{
        'database_name':'source','endpoint':'synthetic-endpoint','database_collation':'Chinese_PRC_CI_AS',
        'tempdb_collation':'Chinese_PRC_CI_AS','compatibility_level':100,'local_datetime':'2026-11-12T08:09:10.123',
        'session_language':'us_english','date_first':7}}
    opts={'state':'measured','database_modified':False,'identity':identity,'context':{
        'database_name':'source','endpoint':'synthetic-endpoint','date_format':'mdy','ansi_nulls':1,
        'ansi_padding':1,'ansi_warnings':1,'arithabort':0,'concat_null_yields_null':1,
        'numeric_roundabort':0,'quoted_identifier':1,'arithignore':0}}
    context_file=tmp_path/'context.json';context_sha=save(context_file,ctx)
    options_file=tmp_path/'options.json';options_sha=save(options_file,opts)
    captures_file=tmp_path/'captures.json';captures_sha=save(captures_file,[])
    recipe_file=tmp_path/'recipe.json';recipe_sha=save(recipe_file,{'synthetic_recipe':True})
    binding={'source_cpt_sha256':cpt_sha,'source_query_sha256':hashlib.sha256(query.encode()).hexdigest(),'dataset':'ds'}
    packet={'source_id':'source','context':{'identity':identity,'source_binding':binding,'parameters':{},
        'recipe_sha256':recipe_sha,'query_sha256':'q'*64,'count_query_sha256':'c'*64},
        'columns':[{'name':'id','sql_type':'int','nullable':False}],
        'rows':[[1],[1]],'complete':True,'truncated':False,'exact_row_count':2}
    snapshot_file=tmp_path/'snapshot.json';snapshot_sha=save(snapshot_file,packet)
    item={'file':str(snapshot_file),'sha256':snapshot_sha,'table':'source','max_rows':10,'stable_multiset_bracket':True}
    manifest_file=tmp_path/'manifest.json';manifest_sha=save(manifest_file,{
        'state':'fresh_scoped_inputs_captured','database_modified':False,'recipe_sha256':recipe_sha,
        'source_binding':binding,'parameters_sha256':hashlib.sha256(n._json({})).hexdigest(),'snapshots':[item]})
    job={'source_cpt':str(cpt),'source_sha256':cpt_sha,'dataset':'ds','parameters':{},'object_bindings':{'dbo.source':'inputs.source'},
        'snapshots':[item],'source_context_file':str(context_file),'source_context_sha256':context_sha,
        'source_options_file':str(options_file),'source_options_sha256':options_sha,
        'native_captures_file':str(captures_file),'native_captures_sha256':captures_sha,'clock_context':CLOCK}
    plan=compile_native_bound_batch(query,parameters={},input_tables=['source'],object_bindings=job['object_bindings'],captures=[],clock_context=CLOCK)
    semantic={'database_collation':'Chinese_PRC_CI_AS','compatibility_level':100,'session_language':'us_english','date_first':7,
        'options':{k:v for k,v in opts['context'].items() if k not in {'database_name','endpoint'}}}
    native={k:plan[k] for k in ['source_sha256','bound_source_sha256','parameters_sha256','bindings_sha256','captures_sha256','clock_context_sha256','guards']}
    native.update(program_sha256=plan['sql_sha256'],native_session_before={'semantic_context':semantic,'query_sha256':'probe'},
        native_session_after={'semantic_context':semantic,'query_sha256':'probe'},
        started_at_utc='2026-11-12T00:00:00+00:00',finished_at_utc='2026-11-12T00:00:01+00:00')
    evidence={'refresh_manifest_file':str(manifest_file),'refresh_manifest_sha256':manifest_sha,
        'refresh_recipe_file':str(recipe_file),'refresh_recipe_sha256':recipe_sha}
    return job,native,evidence


def test_actual_file_input_signatures_preserve_duplicate_rows(tmp_path):
    job,native,evidence=file_attempt(tmp_path)
    verified=n.verify_native_attempt(job,native,evidence)
    assert verified['native_reference_provisional'] is True
    assert verified['native_inputs_sha256']


@pytest.mark.parametrize('field',['captures_sha256','bindings_sha256','parameters_sha256','program_sha256','source_sha256','guards'])
def test_actual_file_recompilation_rejects_changed_execution_pins(tmp_path,field):
    job,native,evidence=file_attempt(tmp_path);native[field]='modified'
    with pytest.raises(ValueError):n.verify_native_attempt(job,native,evidence)


@pytest.mark.parametrize('field',['native_captures_file','source_context_file','source_options_file'])
def test_changed_pinned_input_bytes_are_rejected(tmp_path,field):
    from pathlib import Path
    job,native,evidence=file_attempt(tmp_path);Path(job[field]).write_text('{}')
    with pytest.raises(ValueError):n.verify_native_attempt(job,native,evidence)
