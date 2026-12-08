"""Pure, report-local human instruction provenance; never reusable approval.

The trusted caller validates snapshot bytes before supplying _snapshot_sha256.
Hashes bind records and scopes, not employee authentication or formula truth.
"""
from copy import deepcopy
import hashlib
import json
import re

from .contracts import artifact_hash
from .confirmation import _sha


FORMAT = 'databoat.report-field-directive.v1'
WITNESS_FORMAT = 'databoat.report-field-directive-source.v1'
_ANSWER_KEYS = ('report_id','revision_id','requirement_sha256','candidate_sha256',
    'question_id','question_revision','role','reviewer','decision','notes','scope','idempotency_key')


def _digest(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,ensure_ascii=False,
        separators=(',',':'),allow_nan=False).encode('utf8')).hexdigest()


def _hash(value):
    return isinstance(value,str) and re.fullmatch('[0-9a-f]{64}',value) is not None


def runtime_projection(registry):
    """Noncredential registry identity shared by full and archived runtimes."""
    from .generation import source_identity
    identity=registry.get('source_identity')
    derived=source_identity(registry)
    live_keys={'profile_id','expected_address','remote_resource_routes','captured_linked_route'}
    if identity is not None and live_keys & set(registry) and identity!=derived:
        raise ValueError('Archived identity differs from the current runtime route')
    if identity is None:identity=derived
    if (not isinstance(identity,dict) or set(identity)-{'profile_id','expected_address','routing_sha256','linked_catalogue_sha256'}
            or any(not isinstance(v,str) or not v.strip() for v in identity.values())):
        raise ValueError('Invalid noncredential source identity')
    return {'source_id':registry['source_id'],'database':registry['database'],
        'schema_sha256':registry.get('schema_sha256') or artifact_hash({'resources':registry['resources']}),
        'resources':[{key:deepcopy(resource[key]) for key in ('database','schema','table')} | {
            'columns':[{key:deepcopy(column[key]) for key in ('name','type')}
                       for column in resource['columns']]} for resource in registry['resources']],
        'source_identity':deepcopy(identity)}


def compact_runtime_binding(registry):
    projected=runtime_projection(registry)
    return {key:projected[key] for key in ('source_id','database','schema_sha256','source_identity')} | {
        'resources_sha256':_digest(projected['resources'])}


def _target(requirement,candidate,registry,field_id):
    if ((candidate.get('report_id'),candidate.get('revision_id'),candidate.get('requirement_sha256')) !=
            (requirement['report_id'],requirement['revision_id'],artifact_hash(requirement))):
        raise ValueError('Directive candidate requirement binding mismatch')
    field=next(f for f in requirement['fields'] if f['id']==field_id)
    ref=candidate.get('selected_fields',{}).get(field_id)
    if not isinstance(ref,str) or not ref.startswith('schema:u9:column:dbo.'):
        raise ValueError('Directive requires a saved physical field')
    from .field_selection import column_options
    if ref not in {row['ref_id'] for row in column_options(candidate)}:
        raise ValueError('Directive selected field is outside its original catalog')
    index=candidate.get('index_hash');sources=candidate.get('source_hashes')
    if (not _hash(index) or not isinstance(sources,dict) or not sources
            or any(not isinstance(k,str) or not _hash(v) for k,v in sources.items())):
        raise ValueError('Directive requires frozen index and source fingerprints')
    return {'report_id':requirement['report_id'],'revision_id':requirement['revision_id'],
        'requirement_sha256':artifact_hash(requirement),'index_hash':index,'source_hashes':deepcopy(sources),
        'field':{'field_id':field_id,'label':field['label'],'meaning':field['meaning'],'ref_id':ref},
        'runtime':compact_runtime_binding(registry)}


def _substantive(text,field):
    if not isinstance(text,str) or not text.strip() or len(text)>10000:return False
    value=text.strip().strip('.。!！').casefold()
    neutral={'demo','test','测试','演示','column mapping confirmed','mapping confirmed',
        'use selected column','use this field','use this column','selected column',
        'synthetic mapping','system_test','system_test_synthetic','fieldmapping','field mapping',
        '字段映射已确认','字段确认','选择该字段','已确认'}
    neutral.update(str(field[k]).strip().casefold() for k in ('label','meaning','ref_id'))
    neutral.add(field['ref_id'].removeprefix('schema:u9:column:').casefold())
    return value not in neutral


def _question(candidate,field_id,role):
    from .field_selection import questions
    copy=dict(candidate,questions=candidate.get('questions',[]))
    return next((q for q in questions(copy) if q['question_id']=='field-'+field_id+'-'+role),None)


def _answer_valid(record,binding,question):
    if not isinstance(record,dict) or not question:return False
    if any(k not in record for k in _ANSWER_KEYS) or 'selection' not in record:return False
    payload={k:record[k] for k in _ANSWER_KEYS};payload['selection']=record['selection']
    if not _hash(record.get('candidate_sha256')) or record.get('sha256')!=_sha(payload):return False
    field=binding['field'];selection=record['selection']
    return ((record['report_id'],record['revision_id'],record['requirement_sha256']) ==
        (binding['report_id'],binding['revision_id'],binding['requirement_sha256'])
        and record['role'] in {'finance','it'} and record['role']==question.get('role')
        and record['question_id']==question.get('question_id')
        and record['question_revision']==question.get('revision')
        and not isinstance(record['question_revision'],bool)
        and record['scope']==['field:'+field['field_id']]
        and question.get('scope')=='field:'+field['field_id']
        and isinstance(selection,dict) and set(selection)=={'field_id','ref_id'}
        and selection['field_id']==field['field_id']
        and record['decision'] in {'accepted','rejected','needs_explanation'}
        and (record['decision']!='accepted' or selection['ref_id']==field['ref_id']))


def _original_answer(record,context,requirement):
    """Validate the source selected by a human, before any candidate changed."""
    try:
        if (not isinstance(context,dict) or set(context)!={'version','answer_sha256','candidate','runtime','sha256'}
                or context['version']!=1 or context['answer_sha256']!=record.get('sha256')
                or context['sha256']!=artifact_hash(context)):
            return None
        original=context['candidate'];runtime=context['runtime']
        if (not isinstance(original,dict) or original.get('sha256')!=artifact_hash(original)
                or original['sha256']!=record.get('candidate_sha256')
                or runtime_projection(runtime)!=runtime):return None
        field_id=record['selection']['field_id']
        selected=dict(original.get('selected_fields',{}));selected[field_id]=record['selection']['ref_id']
        binding=_target(requirement,dict(original,selected_fields=selected),runtime,field_id)
        question=_question(original,field_id,record['role'])
        if not _answer_valid(record,binding,question):return None
        witness={'format':WITNESS_FORMAT,'version':1,'answer_sha256':record['sha256'],
            'original_candidate_sha256':original['sha256'],'original_context_sha256':context['sha256'],
            'binding':binding,'question':deepcopy(question)}
        witness['sha256']=artifact_hash(witness)
        return witness
    except (KeyError,StopIteration,TypeError,ValueError):return None


def _witness_valid(record,witness):
    try:
        return (isinstance(witness,dict) and set(witness)=={'format','version','answer_sha256',
            'original_candidate_sha256','original_context_sha256','binding','question','sha256'}
            and witness['format']==WITNESS_FORMAT and witness['version']==1
            and witness['sha256']==artifact_hash(witness)
            and witness['answer_sha256']==record.get('sha256')
            and witness['original_candidate_sha256']==record.get('candidate_sha256')
            and _hash(witness['original_context_sha256'])
            and _answer_valid(record,witness['binding'],witness['question']))
    except (KeyError,TypeError,ValueError):return False


def _intake_contexts(requirement,candidate):
    """Verify raw immutable contexts once; keep only nonrecursive witnesses."""
    result={};records={row.get('sha256'):row for row in candidate.get('field_selection_evidence',[])
                       if isinstance(row,dict)}
    for key,context in candidate.get('field_directive_contexts',{}).items():
        if not isinstance(context,dict):continue
        if context.get('format')==WITNESS_FORMAT:
            if context.get('answer_sha256')==key and context.get('sha256')==artifact_hash(context):
                result[key]=deepcopy(context)
        elif key in records:
            witness=_original_answer(records[key],context,requirement)
            if witness is not None:result[key]=witness
    return result


def _warning(record):
    """Recover the original typed warning; its hash is not the JSON text hash."""
    if not isinstance(record,dict) or record.get('role') not in {'finance','it'}:return None
    text=record.get('warning_text')
    if not isinstance(text,str):return None
    values=[text]
    try:
        value=json.loads(text)
        if isinstance(value,(dict,list)):values=[value]
    except (ValueError,TypeError):pass
    return next((v for v in values if artifact_hash({'warning':v})==record.get('warning_id')),None)


def _warning_scope(record,warning):
    scope=record.get('scope')
    if scope is None and isinstance(warning,dict):
        scope=warning.get('scope')
        if scope is None and isinstance(warning.get('field_id'),str):scope=['field:'+warning['field_id']]
        if scope is None:return []  # Unknown structured scope cannot become report-wide.
    if scope is None or scope=='report' or scope==['report']:return None
    if isinstance(scope,str):scope=[scope]
    if not isinstance(scope,list) or any(not isinstance(x,str) or not x.startswith('field:') for x in scope):return []
    return scope


def _source_valid(source,contexts):
    if not isinstance(source,dict) or source.get('kind') not in {'field_answer','warning'}:return False
    record=source.get('record');binding=source.get('binding')
    if not isinstance(record,dict) or not isinstance(binding,dict):return False
    if source.get('source_sha256')!=_digest(record):return False
    if not _substantive(source.get('text'),binding['field']):return False
    if source['kind']=='field_answer':
        witness=contexts.get(record.get('sha256'))
        return (_witness_valid(record,witness) and source.get('context_sha256')==witness['sha256']
            and witness['binding']==binding and witness['question']==source.get('question')
            and record['decision']=='accepted' and source['text']==record['notes'])
    warning=_warning(record)
    if warning is None or source['text']!=record.get('answer'):return False
    scopes=_warning_scope(record,warning)
    return (_hash(source.get('snapshot_sha256')) and _hash(source.get('snapshot_content_sha256'))
        and record.get('candidate_sha256')==source.get('parent_candidate_sha256')
        and record.get('bundle_sha256')==source.get('parent_bundle_sha256')
        and (scopes is None or 'field:'+binding['field']['field_id'] in scopes))


def _capsule_valid(capsule,target,contexts):
    try:
        return (isinstance(capsule,dict) and capsule.get('format')==FORMAT
            and capsule.get('automatic_business_approval') is False
            and set(capsule)=={'format','source','target','automatic_business_approval','sha256'}
            and capsule.get('sha256')==artifact_hash(capsule)
            and capsule.get('target')==target and _source_valid(capsule.get('source'),contexts)
            and _compatible(capsule['source']['binding'],target))
    except (KeyError,TypeError,ValueError):return False


def _make(source,target):
    result={'format':FORMAT,'source':deepcopy(source),'target':deepcopy(target),'automatic_business_approval':False}
    result['sha256']=artifact_hash(result)
    return result


def _compatible(old,new):
    return (old.get('report_id')==new['report_id'] and
        all(old.get(k)==new[k] for k in ('field','index_hash','source_hashes','runtime')))


def _parent(previous,context,requirement):
    if not isinstance(previous,dict) or not isinstance(context,dict):return None
    try:
        q,c,r=context['requirement'],context['candidate'],context['runtime']
        keys={'version','snapshot_sha256','requirement','candidate','runtime'}
        if (set(context) not in (keys,keys|{'field_directive_contexts'})
                or not isinstance(context.get('field_directive_contexts',{}),dict)
                or context['version']!=1 or not _hash(context['snapshot_sha256'])
                or context['snapshot_sha256']!=previous.get('_snapshot_sha256')
                or previous.get('automatic_approval') is not False
                or previous.get('report_id')!=requirement['report_id'] or q['report_id']!=requirement['report_id']
                or previous.get('revision_id')!=requirement.get('parent_revision_id')
                or q['revision_id']!=previous['revision_id']
                or c.get('sha256')!=artifact_hash(c) or c['sha256']!=previous.get('candidate_sha256')
                or (c['report_id'],c['revision_id'],c['requirement_sha256'])!=
                   (q['report_id'],q['revision_id'],artifact_hash(q))):return None
        return q,c,r
    except (KeyError,TypeError,ValueError):return None


def _latest_answers(candidate,targets):
    latest={}
    evidence=candidate.get('field_selection_evidence',[])
    for i,row in sorted(enumerate(evidence),key=lambda pair:(pair[1].get('id',0) if isinstance(pair[1],dict) and type(pair[1].get('id',0)) is int else 0,pair[0])):
        if not isinstance(row,dict) or not isinstance(row.get('selection'),dict):continue
        field_id=row['selection'].get('field_id');role=row.get('role')
        if field_id in targets and (row.get('report_id'),row.get('revision_id'))==(
                candidate['report_id'],candidate['revision_id']):latest[field_id,role]=row
    return latest


def _answer_directives(requirement,candidate,targets):
    chosen={};blocked=set()
    latest=_latest_answers(candidate,targets)
    for (field_id,role),row in latest.items():
        target=targets[field_id];question=_question(candidate,field_id,role) if isinstance(role,str) else None
        if not _answer_valid(row,target,question):blocked.add(field_id);continue
        if row['decision']!='accepted':blocked.add(field_id);continue
        if _substantive(row['notes'],target['field']):
            context=candidate.get('field_directive_contexts',{}).get(row['sha256'])
            if not _witness_valid(row,context) or not _compatible(context['binding'],target):
                blocked.add(field_id);continue
            # The same original answer cannot acquire a new physical meaning
            # merely because a caller supplied a changed registry or index.
            pinned=[capsule for capsule in candidate.get('report_field_directives',[])
                    if isinstance(capsule,dict) and _capsule_valid(capsule,capsule.get('target'),candidate.get('field_directive_contexts',{}))
                    and capsule['source']['kind']=='field_answer'
                    and capsule['source']['record'].get('sha256')==row.get('sha256')]
            if any(not _compatible(capsule['source']['binding'],target) for capsule in pinned):
                blocked.add(field_id);continue
            source={'kind':'field_answer','record':deepcopy(row),'source_sha256':_digest(row),
                'binding':deepcopy(context['binding']),'question':deepcopy(context['question']),'text':row['notes'],
                'context_sha256':context['sha256']}
            chosen.setdefault(field_id,[]).append(_make(source,target))
    return chosen,blocked


def _local_directives(requirement,candidate,targets):
    """Recheck a frozen parent/current capsule without reopening its ancestors."""
    chosen,blocked=_answer_directives(requirement,candidate,targets)
    explicit=set(chosen)
    for capsule in candidate.get('report_field_directives',[]):
        for field_id,target in targets.items():
            if field_id in explicit or field_id in blocked:continue
            if (_capsule_valid(capsule,target,candidate.get('field_directive_contexts',{})) and
                    capsule['source']['binding']['revision_id']!=requirement['revision_id']):
                chosen.setdefault(field_id,[]).append(deepcopy(capsule))
    return chosen,blocked


def bind_report_directives(requirement,candidate,registry,*,previous_feedback=None,parent_context=None):
    """Return a new candidate, retaining originals and granting no approval."""
    frozen=deepcopy(candidate);targets={}
    contexts=_intake_contexts(requirement,candidate)
    if 'field_directive_contexts' in frozen or contexts:frozen['field_directive_contexts']=contexts
    local=dict(candidate,field_directive_contexts=contexts)
    for field_id in candidate.get('selected_fields',{}):
        try:targets[field_id]=_target(requirement,candidate,registry,field_id)
        except (KeyError,StopIteration,TypeError,ValueError):continue
    chosen,blocked=_answer_directives(requirement,local,targets)
    explicit=set(chosen)
    # A refresh reconstructs inherited authority from the supplied pinned parent.
    # It must not keep an old inherited capsule if that source was withdrawn,
    # changed or became unavailable since the previous refresh.
    parent=_parent(previous_feedback,parent_context,requirement)
    if parent:
        pq,pc,pr=parent
        # Snapshot answers may be later than the applied parent's candidate.
        # Revalidate them before inheriting a still-frozen parent capsule.
        prior_candidate=dict(pc,field_selection_evidence=[*pc.get('field_selection_evidence',[]),
            *previous_feedback.get('candidate_answers',[])])
        parent_contexts=_intake_contexts(pq,prior_candidate)
        # Legacy parent candidates are immutable. A trusted loader can supply
        # separately pinned original contexts without editing that candidate.
        supplied=parent_context.get('field_directive_contexts',{})
        external=_intake_contexts(pq,dict(prior_candidate,field_directive_contexts=supplied))
        conflicts=set(supplied)-set(external)
        conflicts.update(key for key in set(parent_contexts)&set(external)
                         if parent_contexts[key]!=external[key])
        parent_contexts.update({key:value for key,value in external.items() if key not in conflicts})
        for key in conflicts:parent_contexts.pop(key,None)
        prior_candidate['field_directive_contexts']=parent_contexts
        parent_targets={}
        for field_id in pc.get('selected_fields',{}):
            try:parent_targets[field_id]=_target(pq,pc,pr,field_id)
            except (KeyError,StopIteration,TypeError,ValueError):continue
        parent_chosen,parent_blocked=_local_directives(pq,prior_candidate,parent_targets)
        for field_id,target in targets.items():
            if field_id in explicit or field_id in blocked or field_id in parent_blocked:continue
            try:old=_target(pq,pc,pr,field_id)
            except (KeyError,StopIteration,TypeError,ValueError):continue
            if not _compatible(old,target):continue
            for capsule in parent_chosen.get(field_id,[]):
                if _capsule_valid(capsule,old,parent_contexts):
                    if capsule['source']['kind']=='field_answer':
                        key=capsule['source']['record']['sha256'];witness=parent_contexts[key]
                        if key in contexts and contexts[key]!=witness:continue
                        contexts[key]=deepcopy(witness)
                    chosen.setdefault(field_id,[]).append(_make(capsule['source'],target))
            snapshot={k:v for k,v in previous_feedback.items() if k!='_snapshot_sha256'}
            for row in previous_feedback.get('warning_answers',[]):
                warning=_warning(row)
                if (warning is None or row.get('candidate_sha256')!=pc['sha256']
                        or row.get('bundle_sha256')!=previous_feedback.get('bundle_sha256')
                        or not _substantive(row.get('answer'),old['field'])):continue
                scopes=_warning_scope(row,warning)
                if scopes is not None and 'field:'+field_id not in scopes:continue
                source={'kind':'warning','record':deepcopy(row),'source_sha256':_digest(row),
                    'binding':old,'text':row['answer'],'snapshot_sha256':parent_context['snapshot_sha256'],
                    'snapshot_content_sha256':_digest(snapshot),'parent_candidate_sha256':pc['sha256'],
                    'parent_bundle_sha256':previous_feedback.get('bundle_sha256')}
                chosen.setdefault(field_id,[]).append(_make(source,target))
    values={row['sha256']:row for field_id,rows in chosen.items() if field_id not in blocked for row in rows}
    if contexts:frozen['field_directive_contexts']=contexts
    if values:frozen['report_field_directives']=[values[key] for key in sorted(values)]
    else:frozen.pop('report_field_directives',None)
    if frozen!=candidate:frozen['sha256']=artifact_hash(frozen)
    return frozen


def valid_field_directive(candidate,requirement,registry,field_id):
    try:target=_target(requirement,candidate,registry,field_id)
    except (KeyError,StopIteration,TypeError,ValueError):return False
    contexts=candidate.get('field_directive_contexts',{})
    original={row['sha256'] for row in candidate.get('report_field_directives',[]) if _capsule_valid(row,target,contexts)}
    if not original:return False
    # Direct compiler callers must not reuse a capsule after current answers
    # were changed, withdrawn, deleted or moved to another question version.
    active,blocked=_local_directives(requirement,candidate,{field_id:target})
    if field_id in blocked:return False
    return any(row['sha256'] in original and _capsule_valid(row,target,contexts)
               for row in active.get(field_id,[]))


def directive_model_view(candidate,requirement=None,registry=None):
    """Only text, role, selected field and source hashes cross the model boundary."""
    result=[]
    for row in candidate.get('report_field_directives',[]):
        if not isinstance(row,dict) or not _capsule_valid(row,row.get('target'),candidate.get('field_directive_contexts',{})):continue
        source=row['source'];field=row['target']['field']
        target=row['target'];field_id=field['field_id']
        if (any(target.get(key)!=candidate.get(key) for key in
                ('report_id','revision_id','requirement_sha256','index_hash','source_hashes'))
                or candidate.get('selected_fields',{}).get(field_id)!=field['ref_id']):continue
        if requirement is not None:
            if target['requirement_sha256']!=artifact_hash(requirement):continue
            actual=next((f for f in requirement['fields'] if f['id']==field_id),None)
            if actual is None or any(field[k]!=actual[k] for k in ('label','meaning')):continue
            if registry is not None and not valid_field_directive(candidate,requirement,registry,field_id):continue
        latest=_latest_answers(candidate,{field_id:target})
        answers=list(latest.values())
        if any(not _answer_valid(record,target,_question(candidate,field_id,record.get('role')))
               or record.get('decision')!='accepted' for record in answers):continue
        current=source['binding']['revision_id']==candidate.get('revision_id')
        if current:
            if (source['kind']!='field_answer' or source['record'] not in answers
                    or candidate.get('field_directive_contexts',{}).get(source['record']['sha256'],{}).get('sha256')!=source['context_sha256']):continue
        elif any(_substantive(record.get('notes'),field) for record in answers):continue
        result.append({'text':source['text'],'role':source['record']['role'],'field_id':field['field_id'],
            'ref_id':field['ref_id'],'source_sha256':source['source_sha256'],'directive_sha256':row['sha256']})
    grouped={}
    for row in result:grouped.setdefault((row['source_sha256'],row['role'],row['text']),[]).append(row)
    compact=[]
    for key,rows in grouped.items():
        if len(rows)==1:compact.append(rows[0]);continue
        compact.append({'text':key[2],'role':key[1],'source_sha256':key[0],
            'fields':[{k:row[k] for k in ('field_id','ref_id','directive_sha256')} for row in rows]})
    return compact
