"""File-backed requirements workflow. No implicit model calls or live connections."""
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re

from .contracts import artifact_hash, load_requirement
from .confirmation import ConfirmationStore
from .execution import prepare_query, execute_query, native_fetcher, digest
from .generation import generate_sql, propose_query_contract
from report_agent.presentation.html_report import render_report


def _read(path):
    return json.loads(Path(path).read_text(encoding='utf-8-sig'))


def _write(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix('.tmp')
    with temporary.open('w', encoding='utf8') as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
    temporary.chmod(0o600)
    temporary.replace(path)


@contextmanager
def _lock(path):
    """OS lock released on process death. The lock file itself is not ownership."""
    with path.open('a+b') as stream:
        if os.name == 'nt':
            import msvcrt
            if stream.tell() == 0:
                stream.write(b'0'); stream.flush()
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            yield
        finally:
            if os.name == 'nt':
                stream.seek(0); msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(stream, fcntl.LOCK_UN)


def _load_checked(path):
    value = _read(path)
    if value.get('sha256') != artifact_hash(value):
        raise ValueError('Stored artifact fingerprint mismatch')
    return value


def _client(job, root):
    from report_agent.agents.codex_exec import CodexExecClient, CodexExecConfig
    model = job['model']
    # No arbitrary config objects are sent to the model. This path config stays local.
    config = CodexExecConfig(workspace=Path(model['workspace']), codex_home=Path(model['codex_home']),
                             executable=model.get('executable','codex'), model=model['name'],
                             reasoning_effort=model.get('reasoning_effort','low'),
                             audit_directory=root/'model-audit')
    return CodexExecClient(config)


def _validate_answers(candidate, confirmation):
    from .field_selection import questions as field_questions
    questions = {q['question_id']:q for q in field_questions(candidate)}
    for answer in confirmation['current_answers']:
        question = questions[answer['question_id']]
        if (answer['role'] != question['role'] or answer['scope'] != [question['scope']]
                or answer['question_revision'] != question['revision']):
            raise ValueError('Saved answer does not match the frozen question registry')


def _with_feedback_capture(result, receipt):
    if receipt is None:return result
    result['feedback_capture']=receipt
    tasks=[task for task in result.get('technical_tasks',[]) if task.get('kind')!='feedback_capture_failed']
    if receipt['state']=='failed':
        tasks.append({'kind':'feedback_capture_failed','owner':'framework_manager',
            'requires_company_answer':False,'receipt_file':receipt['receipt_file']})
    result['technical_tasks']=tasks
    return result


def _report_directive_sources(job, path):
    """Load only explicitly pinned feedback; never discover a CLI parent task."""
    if not job.get('previous_feedback_file'):
        if job.get('previous_feedback_context_file'):
            raise ValueError('Previous directive context requires a pinned feedback snapshot')
        return None, None
    def pinned(key, fingerprint):
        with path(key).open('rb') as stream:
            raw=stream.read(64*1024*1024+1)
        if len(raw)>64*1024*1024 or hashlib.sha256(raw).hexdigest()!=job.get(fingerprint):
            raise ValueError('Report directive source fingerprint changed')
        def unique(pairs):
            value={}
            for key,item in pairs:
                if key in value:raise ValueError('Duplicate report directive source key')
                value[key]=item
            return value
        value=json.loads(raw.decode('utf-8-sig'),object_pairs_hook=unique,
                         parse_constant=lambda value: (_ for _ in ()).throw(ValueError('Nonfinite directive source')))
        if not isinstance(value,dict):raise ValueError('Report directive source must be an object')
        return value,hashlib.sha256(raw).hexdigest()
    try:
        previous,digest=pinned('previous_feedback_file','previous_feedback_sha256')
    except (OSError,ValueError):
        # Historical optional archival inputs retain their existing nonfatal
        # handling. An explicitly declared directive context must fail closed.
        if job.get('previous_feedback_context_file'):raise
        return None,None
    previous['_snapshot_sha256']=digest
    context=previous.get('directive_context')
    if context is not None:
        if not isinstance(context,dict):raise ValueError('Invalid embedded report directive context')
        context={**context,'snapshot_sha256':digest}
    if job.get('previous_feedback_context_file'):
        supplied,_=pinned('previous_feedback_context_file','previous_feedback_context_sha256')
        if supplied.get('snapshot_sha256')!=digest:
            raise ValueError('Report directive context snapshot fingerprint mismatch')
        if context is not None and context!=supplied:
            raise ValueError('Conflicting report directive contexts')
        context=supplied
    return previous,context


def _directive_runtime_projection(runtime):
    """Private provenance needs physical metadata, never connection config."""
    from .report_directives import runtime_projection
    return runtime_projection(runtime)


def _answer_directive_contexts(job,path,requirement,candidate,records):
    """Load administrator-pinned or Portal-owned immutable source witnesses."""
    from copy import deepcopy
    contexts=deepcopy(candidate.get('field_directive_contexts',{}))
    if not isinstance(contexts,dict):raise ValueError('Invalid field directive contexts')
    if job.get('report_directive_contexts_file'):
        raw=path('report_directive_contexts_file').read_bytes()
        if len(raw)>64*1024*1024 or hashlib.sha256(raw).hexdigest()!=job.get('report_directive_contexts_sha256'):
            raise ValueError('Field directive context file fingerprint changed')
        supplied=json.loads(raw.decode('utf-8-sig'))
        if not isinstance(supplied,dict):raise ValueError('Field directive context map required')
        for key,value in supplied.items():
            if key in contexts and contexts[key]!=value:
                # An intake may have compacted an already validated witness.
                if contexts[key].get('original_context_sha256')!=value.get('sha256'):
                    raise ValueError('Conflicting field directive source contexts')
            else:contexts[key]=value
    if job.get('confirmation_db'):
        directory=path('confirmation_db').parent/'field-guidance-contexts'
        for record in records:
            fingerprint=record.get('sha256') if isinstance(record,dict) else None
            if not isinstance(fingerprint,str) or not re.fullmatch('[a-f0-9]{64}',fingerprint) or fingerprint in contexts:continue
            source=directory/(fingerprint+'.json')
            if source.is_file():
                if source.stat().st_size>64*1024*1024:raise ValueError('Field directive context exceeds byte budget')
                from .report_directives import _original_answer
                witness=_original_answer(record,_read(source),requirement)
                if witness is not None:contexts[fingerprint]=witness
    return contexts


def _refresh_report_directives(job,path,root,requirement,candidate,candidate_path,*,confirmation=None):
    """Shared Portal/CLI intake before planning or either resolution cache."""
    from copy import deepcopy
    from .report_directives import bind_report_directives, _substantive
    merged=deepcopy(candidate)
    if confirmation is not None:
        from .field_selection import summary as selection_summary
        state=selection_summary(candidate,confirmation)
        records=list(merged.get('field_selection_evidence',[]))
        for record in confirmation.get('current_answers',[]):
            if isinstance(record.get('selection'),dict) and record not in records:records.append(record)
        if records:merged['field_selection_evidence']=records
        if state['complete']:
            merged['selected_fields']=state['consensus']
            merged['selection_sha256']=state['sha256']
    previous,context=_report_directive_sources(job,path)
    def noted(records,source_requirement=requirement):
        fields={field['id']:field for field in source_requirement['fields']}
        return any(isinstance(row,dict) and isinstance(row.get('selection'),dict)
            and row.get('decision')=='accepted' and row['selection'].get('field_id') in fields
            and _substantive(row.get('notes'),{
                **fields[row['selection']['field_id']],'ref_id':row['selection'].get('ref_id','')}) for row in records)
    # The optional channel must not require a runtime for historical workflows
    # whose already-frozen contract never used human formula instructions.
    if ('report_field_directives' not in candidate
            and not noted(merged.get('field_selection_evidence',[]))
            and not (previous and (noted(previous.get('candidate_answers',[]))
                or any(isinstance(row,dict) and row.get('answer') for row in previous.get('warning_answers',[]))
                or (context and (context.get('candidate',{}).get('report_field_directives')
                    or noted(context.get('candidate',{}).get('field_selection_evidence',[]),context['requirement'])))))):
        return candidate
    runtime=_read(path('runtime'))
    contexts=_answer_directive_contexts(job,path,requirement,merged,merged.get('field_selection_evidence',[]))
    if contexts:merged['field_directive_contexts']=contexts
    bound=bind_report_directives(requirement,merged,runtime,
        previous_feedback=previous,parent_context=context)
    # Do not mutate historical jobs merely for an empty optional channel.
    if not bound.get('report_field_directives') and 'report_field_directives' not in candidate:
        return candidate
    if bound==candidate:return candidate
    root=Path(root);_write(root/'candidate-history'/(candidate['sha256']+'.json'),candidate)
    for key in ('query_contract','planning_pending','execution_resolution','selection_resolution_policy'):
        bound.pop(key,None)
    selected=bound.get('selected_fields',{})
    bound['missing']=[item for item in bound.get('missing',[]) if not (isinstance(item,dict)
        and item.get('code')=='field_mapping_missing' and item.get('field_id') in selected)]
    bound['fields']=[dict(field,status='selected') if field['field_id'] in selected else field
                     for field in bound.get('fields',[])]
    bound['sha256']=artifact_hash(bound)
    _write(candidate_path,bound)
    return bound


def run_job(job_path, *, stage='all', live=False, client=None, fetch=None):
    if stage not in {'prepare','generate','render','all'}:
        raise ValueError('Unsupported workflow stage')
    job_path = Path(job_path).resolve(); job = _read(job_path)
    base = job_path.parent

    def path(key):
        return (base/str(job[key])).resolve()

    requirement = load_requirement(_read(path('requirement')))
    for value in (requirement['report_id'], requirement['revision_id']):
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,100}', value):
            raise ValueError('Stable filesystem-safe report/revision ID required')
    root = path('output')/requirement['report_id']/requirement['revision_id']
    root.mkdir(parents=True, exist_ok=True)
    with _lock(root/'workflow.lock'):
        feedback_capture=None
        if live and job.get('knowledge_db') and job.get('previous_feedback_file'):
            from core.semantics.portal_feedback import capture_html_feedback
            feedback_capture=capture_html_feedback(database=path('knowledge_db'),
                snapshot_path=path('previous_feedback_file'),expected_sha256=job.get('previous_feedback_sha256'),
                requirement=requirement,output=root)
            try:
                _write(root/'feedback-capture-status.json',{'feedback_capture':feedback_capture})
            except OSError as error:
                feedback_capture={**feedback_capture,'state':'failed','receipt_error_type':type(error).__name__}
        result=_run(job, path, root, requirement, stage, live, client, fetch)
        if feedback_capture is not None:
            result=_with_feedback_capture(result,feedback_capture)
            _write(root/'status.json',result)
        return result


def _run(job, path, root, requirement, stage, live, client, fetch):
    candidate_path = path('candidate') if job.get('candidate') else root/'candidate.json'
    if not candidate_path.exists():
        from report_agent.evidence.index import NormalizedEvidenceIndex
        from .candidates import prepare_candidates
        candidate = prepare_candidates(requirement, NormalizedEvidenceIndex.load(path('index')), {},
                                       table_budget=job.get('table_budget',20),
                                       max_schema_records=job.get('max_schema_records',5000))
        if job.get('workflow_mode') == 'excel_it':
            candidate['review_roles']=['it']
            candidate['questions']=[q for q in candidate['questions'] if q['role']=='it']
        candidate['parameter_values']=job.get('parameters',{})
        candidate['scope_bindings']=job.get('scope_bindings',{
            p['name']:p['name'] for p in requirement['parameters'] if p['name'] in requirement['scope']})
        candidate['sha256']=artifact_hash(candidate)
        if job.get('knowledge_db'):
            from report_agent.knowledge.store import KnowledgeStore
            from report_agent.knowledge.integration import attach_confirmed_knowledge
            candidate=attach_confirmed_knowledge(candidate,requirement,_read(path('runtime')),
                                                 KnowledgeStore(path('knowledge_db')),
                                                 job.get('knowledge_context',{}).get('on_date',datetime.now(timezone.utc).date().isoformat()),
                                                 scope_bindings=job.get('semantic_scope_bindings'),
                                                 retrieval_context=job.get('knowledge_context'))
        if job.get('business_knowledge_context'):
            if not job.get('knowledge_db'):
                raise ValueError('Explicit shared database required for business definitions')
            from core.semantics.consumer_definitions import attach_business_knowledge
            candidate=attach_business_knowledge(candidate,requirement,path('knowledge_db'),job['business_knowledge_context'])
        _write(candidate_path, candidate)
    candidate = _load_checked(candidate_path)
    if candidate.get('business_knowledge_context')!=job.get('business_knowledge_context'):
        raise ValueError('Business definition context changed; retain original candidate and create a new revision')
    if stage!='render' and candidate.get('business_knowledge_context') is not None:
        from core.semantics.consumer_definitions import assert_current_business_knowledge
        try:
            assert_current_business_knowledge(candidate)
        except ValueError:
            presentation=job.get('presentation') or {'columns':[{'name':f['id'],'label':f['label']} for f in requirement['fields']]}
            presentation=dict(presentation,title=requirement.get('title',requirement['report_id']),
                report_id=requirement['report_id'],revision_id=requirement['revision_id'],scope=requirement['scope'])
            return _render_state(root,presentation,None,
                ['已保存字段及原报表保留；适用知识版本已变化，由系统重建候选后继续，不需要重复回答业务定义。'],
                'awaiting_knowledge_revision',candidate_path)
    if candidate.get('knowledge_retrieval_context') != job.get('knowledge_context'):
        raise ValueError('Knowledge retrieval context changed; create a new revision')
    if (candidate.get('review_roles') == ['it']) != (job.get('workflow_mode') == 'excel_it'):
        raise ValueError('Candidate review mode differs from trusted job')
    if (candidate['requirement_sha256'], candidate['report_id'], candidate['revision_id']) != (
            artifact_hash(requirement),requirement['report_id'],requirement['revision_id']):
        raise ValueError('Candidate requirement/revision binding mismatch')
    if candidate.get('parameter_values') != job.get('parameters',{}):
        raise ValueError('Business parameter values differ from confirmed candidate; create a new revision')
    bindings=candidate.get('scope_bindings',{})
    if not isinstance(bindings,dict):
        raise ValueError('Explicit scope parameter bindings required')
    for parameter, scope_name in bindings.items():
        if parameter not in candidate['parameter_values'] or scope_name not in requirement['scope']:
            raise ValueError('Unknown scope parameter binding')
        scope=requirement['scope'][scope_name]
        if scope['state']=='confirmed' and scope['value']!=candidate['parameter_values'][parameter]:
            raise ValueError('Business parameter contradicts declared scope')
    if stage!='render':
        current=None
        if path('confirmation_db').is_file():
            from .field_selection import questions as directive_questions
            current=ConfirmationStore(path('confirmation_db')).snapshot(requirement['report_id'],requirement['revision_id'],
                artifact_hash(requirement),candidate['sha256'],
                {q['question_id']:q['revision'] for q in directive_questions(candidate)})
            _validate_answers(candidate,current)
        candidate=_refresh_report_directives(job,path,root,requirement,candidate,candidate_path,confirmation=current)
    # Excel intake has a separate model ranking stage before any IT choices or SQL planning.
    if job.get('workflow_mode')=='excel_it' and not candidate.get('selected_fields'):
        presentation=job.get('presentation') or {'title':requirement.get('title',requirement['report_id']),
            'columns':[{'name':f['id'],'label':f['label']} for f in requirement['fields']],'charts':[]}
        presentation=dict(presentation,report_id=requirement['report_id'],revision_id=requirement['revision_id'],scope=requirement['scope'])
        if not candidate.get('field_recommendation') and 'model' in job and (live or client is not None):
            from .generation import recommend_fields
            key=candidate['sha256'];attempt=root/('recommendation-'+key+'.attempt.json')
            result=root/('recommendation-'+key+'.json')
            if result.exists():
                recommendations=_load_checked(result)
            elif attempt.exists():
                return _render_state(root,presentation,None,['字段推荐尚未完成，请管理员检查私有调用记录；未自动重复调用。'],
                    'recommendation_rejected' if _read(attempt).get('state')=='rejected' else 'unknown_generation',candidate_path)
            else:
                _write(attempt,{'state':'started','candidate_sha256':key})
                try:
                    recommendations=recommend_fields(requirement,candidate,client or _client(job,root))
                    recommendations['sha256']=artifact_hash(recommendations)
                    _write(result,recommendations)
                    _write(attempt,{'state':'complete','recommendation_sha256':recommendations['sha256']})
                except Exception as exc:
                    state='rejected' if isinstance(exc,ValueError) else 'unknown'
                    _write(attempt,{'state':state,'reason':str(exc),'error_type':type(exc).__name__})
                    return _render_state(root,presentation,None,['字段推荐尚未完成，请管理员检查私有调用记录；未自动重复调用。'],
                        'recommendation_rejected' if state=='rejected' else 'unknown_generation',candidate_path)
            if (recommendations['candidate_sha256']!=key or
                    recommendations['requirement_sha256']!=artifact_hash(requirement)):
                raise ValueError('Recommendation input bindings changed')
            from .field_selection import column_options
            options={o['ref_id']:o for o in column_options(candidate)}
            _write(root/'candidate-history'/(key+'.json'),candidate)
            from .field_selection import questions as ranking_questions
            saved=ConfirmationStore(path('confirmation_db')).snapshot(requirement['report_id'],requirement['revision_id'],
                artifact_hash(requirement),key,{q['question_id']:q['revision'] for q in ranking_questions(candidate)})
            candidate['field_selection_evidence']=candidate.get('field_selection_evidence',[])+[
                r for r in saved['current_answers'] if r.get('selection',{}).get('field_id')]
            by_field={r['field_id']:r for r in recommendations['fields']}
            candidate['fields']=[dict(f,metadata_alternatives=f.get('metadata_alternatives',f.get('alternatives',[])),
                alternatives=[dict(options[r['ref_id']],reason=r['reason'],rank=i+1,
                recommendation_origin='catalog_investigation' if by_field[f['field_id']].get('suggestion_kind')=='investigation' else 'agent',semantic_status='pending')
                for i,r in enumerate(by_field[f['field_id']]['candidates'])],
                recommendation_pending=by_field[f['field_id']]['pending']) for f in candidate['fields']]
            suggested={f['field_id'] for f in candidate['fields'] if f['alternatives']}
            candidate['missing']=[m for m in candidate.get('missing',[]) if not
                (isinstance(m,dict) and m.get('code')=='field_mapping_missing' and m.get('field_id') in suggested)]
            candidate['field_recommendation']={'origin':'agent','sha256':recommendations['sha256'],
                'automatic_approval':False,'usage':recommendations['usage']}
            candidate['sha256']=artifact_hash(candidate);_write(candidate_path,candidate)
        if candidate.get('field_recommendation'):
            from .generation import ensure_recommendation_coverage
            from .field_selection import column_options
            rows=[{'field_id':f['field_id'],'candidates':f.get('alternatives',[]),
                   'pending':f.get('recommendation_pending',[])} for f in candidate['fields']]
            covered=ensure_recommendation_coverage(requirement,candidate,rows)
            changed=[r for r in covered if r.get('suggestion_kind')=='investigation']
            if changed:
                _write(root/'candidate-history'/(candidate['sha256']+'.json'),candidate)
                from .field_selection import questions as coverage_questions
                saved=ConfirmationStore(path('confirmation_db')).snapshot(requirement['report_id'],requirement['revision_id'],
                    artifact_hash(requirement),candidate['sha256'],{q['question_id']:q['revision'] for q in coverage_questions(candidate)})
                candidate['field_selection_evidence']=candidate.get('field_selection_evidence',[])+[
                    r for r in saved['current_answers'] if r.get('selection',{}).get('field_id')]
                options={o['ref_id']:o for o in column_options(candidate)}
                additions={r['field_id']:r for r in changed}
                for field in candidate['fields']:
                    if field['field_id'] not in additions:continue
                    r=additions[field['field_id']]
                    field['alternatives']=[dict(options[a['ref_id']],reason=a['reason'],rank=i+1,
                        recommendation_origin='catalog_investigation',semantic_status='pending')
                        for i,a in enumerate(r['candidates'])]
                    field['recommendation_pending']=r['pending']
                candidate['sha256']=artifact_hash(candidate);_write(candidate_path,candidate)
        return _render_state(root,presentation,None,['等待IT逐字段核对推荐候选，尚未生成SQL或查询数据库。'],
                             'awaiting_confirmation',candidate_path)
    planning_unknown = False
    planning_rejected = False
    if not candidate.get('query_contract') and stage != 'render' and (live or client is not None):
        client = client or _client(job, root)
        key = candidate['sha256']
        attempt = root/('planning-'+key+'.attempt.json')
        result = root/('planning-'+key+'.json')
        proposal = None
        if result.exists():
            proposal = _load_checked(result)
        elif attempt.exists():
            planning_rejected = _read(attempt).get('state') == 'rejected'
            planning_unknown = not planning_rejected
        else:
            _write(attempt, {'state':'started','candidate_sha256':key})
            try:
                if job.get('workflow_mode') == 'excel_it':
                    from .partial_preview import record_planning_draft
                    proposal = propose_query_contract(requirement,candidate,_read(path('runtime')),client,
                        save_draft=lambda plan: record_planning_draft(root,requirement,candidate,plan))
                else:
                    proposal = propose_query_contract(requirement,candidate,_read(path('runtime')),client)
                proposal['sha256'] = artifact_hash(proposal)
                _write(result,proposal)
                _write(attempt,{'state':'complete','proposal_sha256':proposal['sha256']})
            except ValueError as exc:
                _write(attempt,{'state':'rejected','error_type':type(exc).__name__,
                                'reason':str(exc),'candidate_sha256':key,'field_issues':getattr(exc,'field_issues',[])})
                planning_rejected = True
            except Exception as exc:
                _write(attempt,{'state':'unknown','error_type':type(exc).__name__})
                planning_unknown = True
        if proposal is not None:
            if proposal['candidate_sha256'] != key or proposal['requirement_sha256'] != artifact_hash(requirement):
                raise ValueError('Planning proposal input bindings changed')
            if proposal.get('semantic_status')=='needs_evidence' and proposal.get('query_contract') is None:
                presentation=job.get('presentation') or {'columns':[{'name':f['id'],'label':f['label']} for f in requirement['fields']]}
                presentation=dict(presentation,title=requirement.get('title',requirement['report_id']),report_id=requirement['report_id'],revision_id=requirement['revision_id'],scope=requirement['scope'])
                return _render_state(root,presentation,None,proposal['pending']+['字段选择已保留；关联与范围未明确，当前未执行查询。'],
                    'awaiting_mapping',candidate_path)
            _write(root/'candidate-history'/(key+'.json'),candidate)
            candidate={**candidate,'query_contract':proposal['query_contract'],
                       'planning_pending':proposal['pending']}
            if proposal.get('execution_resolution'):
                candidate['execution_resolution']=proposal['execution_resolution']
            candidate['sha256']=artifact_hash(candidate)
            _write(candidate_path,candidate)
    if 'knowledge_entries' in candidate:
        if candidate.get('knowledge_scope_bindings',{}) != (job.get('semantic_scope_bindings') or {}):
            raise ValueError('Semantic scope bindings changed; create a new revision')
        from .generation import _knowledge_usage
        _write(root/'semantic-knowledge.json',{'context':candidate.get('knowledge_context'),
            'entries':candidate['knowledge_entries'],'usage':_knowledge_usage(candidate),
            'retrieval_receipt':candidate.get('knowledge_use_receipt'),
            'scope':'frozen context for proposal; not automatic approval'})
    from .field_selection import questions as field_questions
    questions = field_questions(candidate)
    if len({q['question_id'] for q in questions}) != len(questions):
        raise ValueError('Duplicate confirmation questions')
    store = ConfirmationStore(path('confirmation_db'))
    confirmation = store.snapshot(requirement['report_id'], requirement['revision_id'],
                                  artifact_hash(requirement), candidate['sha256'],
                                  {q['question_id']:q['revision'] for q in questions})
    _validate_answers(candidate, confirmation)
    _write(root/'confirmation.json', confirmation)
    from .field_selection import review_roles, summary as selection_summary
    ready = all('report' in confirmation['approved_scopes'].get(role,[]) for role in review_roles(candidate))
    if job.get('workflow_mode') == 'excel_it':
        selected=selection_summary(candidate,confirmation)
        ready = ready and selected['complete'] and candidate.get('selected_fields')==selected['consensus']
    state = 'awaiting_confirmation' if not ready else 'scoped_confirmation_ready'
    snapshot = None; pending_items = list(candidate.get('missing', []))
    presentation = job.get('presentation') or {
        'title':requirement.get('title',requirement['report_id']),
        'columns':[{'name':f['id'],'label':f['label']} for f in requirement['fields']], 'charts':[]}
    presentation = dict(presentation, report_id=requirement['report_id'], revision_id=requirement['revision_id'],
                        scope=requirement['scope'])
    if planning_rejected:
        field_issues=_read(attempt).get('field_issues',[])
        return _render_state(root,presentation,None,field_issues+['查询方案未通过确定性校验，未执行取数。管理员可查看私有原因并修订；已有记录保留。'],
                             'planning_rejected',candidate_path)
    if planning_unknown:
        return _render_state(root,presentation,None,['候选规划调用结果不确定，未自动重放。'],
                             'unknown_generation',candidate_path)
    query_path = root/('query-'+candidate['sha256']+'.json')
    unknown_scope=(any(value['state']!='confirmed' for value in requirement['scope'].values())
                   or bool(candidate.get('planning_pending'))
                   or not set(requirement['scope']).issubset(set(bindings.values())))
    if ready and unknown_scope:
        state='awaiting_mapping'
        pending_items.append('需求仍有未确认业务范围；请明确后提交新版本，未执行查询。')
    if ready and not unknown_scope and stage in {'generate','all'}:
        if client is None and not live:
            raise ValueError('Explicit --live required for model and database access')
        if not candidate.get('query_contract'):
            state = 'awaiting_mapping'
            pending_items.append('候选尚无完整选定取数契约；请生成提案或由IT补充，再确认新候选版本。')
        else:
            contract = candidate['query_contract']
            if [c['name'] for c in contract['columns']] != [f['id'] for f in requirement['fields']]:
                raise ValueError('Selected query fields changed the original requirement')
            if set(contract['parameters']) != {p['name'] for p in requirement['parameters']}:
                raise ValueError('Selected query parameter declarations changed')
            client = client or _client(job, root)
            if query_path.exists():
                query = _load_checked(query_path)
            else:
                attempt = query_path.with_suffix('.attempt.json')
                if attempt.exists():
                    return _render_state(root, presentation, None, ['模型调用结果不确定，禁止自动重放。'],
                                         'unknown_generation', candidate_path)
                _write(attempt, {'state':'started','candidate_sha256':candidate['sha256']})
                try:
                    query = generate_sql(requirement,candidate,confirmation,client)
                    query['sha256'] = artifact_hash(query); _write(query_path,query)
                    _write(attempt,{'state':'complete','query_sha256':query['sha256']})
                except Exception as exc:
                    _write(attempt,{'state':'unknown','error_type':type(exc).__name__})
                    return _render_state(root,presentation,None,['模型未得到可验证结果；私有记录保留。'],
                                         'unknown_generation',candidate_path)
            if query.get('pending'):
                state = 'awaiting_mapping'; pending_items.extend(query['pending'])
            else:
                plan = prepare_query(query['sql'],job.get('parameters',{}),contract,max_rows=job.get('max_rows',1000))
                execution_key = digest({'plan':plan,'candidate':candidate['sha256']})
                result_path = root/('result-'+execution_key+'.json')
                attempt = root/('execution-'+execution_key+'.json')
                if result_path.exists():
                    snapshot = _load_checked(result_path)
                    if (snapshot['query_sha256']!=plan['query_sha256'] or
                            snapshot['parameters_sha256']!=plan['parameters_sha256'] or
                            snapshot['contract_sha256']!=plan['contract_sha256']):
                        raise ValueError('Stored execution bindings changed')
                    _write(root/'latest-result.json',{'path':result_path.name,'sha256':snapshot['sha256'],
                                                     'candidate_sha256':candidate['sha256'],
                                                     'parameters_sha256':plan['parameters_sha256']})
                    state='execution_verified'
                elif attempt.exists():
                    state='unknown_execution'; pending_items.append('取数结果不确定，未自动重复查询。')
                else:
                    if fetch is None:
                        if not live:
                            raise ValueError('Explicit --live required for database access')
                        runtime = _read(path('runtime'))
                        for key in ('source_id','database'):
                            if runtime[key] != contract[key]:
                                raise ValueError('Private runtime differs from confirmed source registry')
                        from .generation import source_identity
                        identity = source_identity(runtime)
                        if not identity or identity != contract.get('source_identity') or artifact_hash(identity)!=contract.get('source_identity_sha256'):
                            raise ValueError('Private endpoint/profile differs from confirmed source identity')
                        registry={(r['database'],r['schema'],r['table']):r for r in runtime['resources']}
                        if any(registry.get((r['database'],r['schema'],r['table'])) != r for r in contract['resources']):
                            raise ValueError('Private runtime differs from confirmed source registry')
                        fetch = native_fetcher(runtime)
                    _write(attempt, {'state':'started','query_sha256':query['sha256']})
                    try:
                        snapshot=execute_query(plan,fetch); _write(result_path,snapshot)
                        _write(attempt,{'state':'complete','result_sha256':snapshot['sha256']})
                        _write(root/'latest-result.json',{'path':result_path.name,'sha256':snapshot['sha256'],
                                                       'candidate_sha256':candidate['sha256'],'parameters_sha256':plan['parameters_sha256']})
                        state='execution_verified'
                    except Exception as exc:
                        _write(attempt,{'state':'unknown','error_type':type(exc).__name__})
                        state='unknown_execution'; pending_items.append('取数失败或结果不确定，禁止自动重放。')
    if stage=='render' and ready and not unknown_scope and (root/'latest-result.json').exists():
        receipt = _read(root/'latest-result.json')
        if (receipt['candidate_sha256'] != candidate['sha256'] or
                receipt['parameters_sha256'] != digest(job.get('parameters',{}))):
            raise ValueError('Stored result no longer matches current candidate/parameters')
        name=receipt['path']
        if Path(name).name != name:
            raise ValueError('Result path must remain in revision directory')
        snapshot=_load_checked(root/name)
        if snapshot['sha256']!=receipt['sha256']:
            raise ValueError('Stored result receipt changed')
        state='execution_verified'
    if not ready:
        if job.get('workflow_mode')=='excel_it' and candidate.get('execution_resolution'):
            pending_items=[p for p in pending_items if not isinstance(p,dict) or p.get('code')!='semantic_confirmation_pending']
        else:
            pending_items.append('需IT确认本版字段、范围与取数方案；未执行查询。' if job.get('workflow_mode')=='excel_it' else
                                 '需财务确认业务范围，IT确认所选物理取数路径；未执行查询。')
    else:
        pending_items=[p for p in pending_items if not isinstance(p,dict) or p.get('code')!='semantic_confirmation_pending']
    return _render_state(root,presentation,snapshot,pending_items,state,candidate_path)


def _render_state(root,presentation,snapshot,pending,state,candidate_path):
    from report_agent.presentation.html_report import normalize_pending
    pending=normalize_pending(pending,has_snapshot=snapshot is not None)
    if snapshot is not None:
        if snapshot.get('sha256') != artifact_hash(snapshot):
            raise ValueError('Result snapshot fingerprint changed')
        snapshot={k:snapshot[k] for k in ('columns','rows','complete','query_sha256',
                                        'parameters_sha256','executed_at','source_id','unretrieved_columns') if k in snapshot}
    from report_agent.presentation import html_report
    assets=Path(html_report.__file__).parent/'assets'
    renderer_fingerprint=digest({p.name:hashlib.sha256(p.read_bytes()).hexdigest()
                                for p in [Path(html_report.__file__),*sorted(assets.iterdir())] if p.is_file()})
    key=digest({'presentation':presentation,'snapshot':snapshot,'pending':pending,'renderer':renderer_fingerprint})
    bundle=root/'reports'/key
    receipt_path=root/'bundle-receipts'/(key+'.json')
    if not bundle.exists():
        manifest=render_report(presentation,snapshot,bundle,pending=pending)
        _write(receipt_path,{'input_sha256':key,'bundle_sha256':manifest['bundle_sha256']})
    else:
        from report_agent.presentation.html_report import validate_report_bundle
        manifest=validate_report_bundle(bundle)
        if not receipt_path.exists() or _read(receipt_path)!={'input_sha256':key,'bundle_sha256':manifest['bundle_sha256']}:
            raise ValueError('Report bundle is not bound to the expected workflow inputs')
    result={'state':'html_ready' if snapshot is not None else state,
            'delivery_scope':manifest['delivery_scope'],'html':str(bundle/'index.html'),
            'bundle_sha256':manifest['bundle_sha256'],'candidate':str(candidate_path),
            'business_approved':False,'pending':pending}
    result['row_count']=len(snapshot['rows']) if snapshot is not None else 0
    result['retrieval_status']=('not_retrieved' if snapshot is None else 'rows_available' if snapshot['rows'] else 'query_executed_empty')
    if snapshot and snapshot.get('unretrieved_columns'):
        result['unretrieved_columns']=snapshot['unretrieved_columns']
        result['retrieval_status']='partial_columns_available' if snapshot['rows'] else 'partial_columns_empty'
    result['executed_at']=snapshot.get('executed_at') if snapshot is not None else None
    if (root/'semantic-knowledge.json').is_file():
        result['semantic_knowledge_snapshot']=str(root/'semantic-knowledge.json')
    if (root/'feedback-capture-status.json').is_file():
        result=_with_feedback_capture(result,_read(root/'feedback-capture-status.json')['feedback_capture'])
    _write(root/'status.json',result)
    return result
