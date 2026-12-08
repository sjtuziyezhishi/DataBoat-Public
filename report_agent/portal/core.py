"""Portal orchestration of the existing requirements engine, never browser SQL."""
import hashlib
import json
import re
import time
import traceback
import uuid
import sqlite3
from datetime import datetime
from pathlib import Path

from report_agent.requirements.confirmation import ConfirmationStore
from report_agent.requirements.contracts import artifact_hash, load_requirement
from report_agent.requirements.workflow import _write, _lock
from core.framework import run_html as run_job, portal_config
from .store import Store
from report_agent.requirements.field_selection import column_options,questions as field_questions,summary as selection_summary,review_roles


def read(path):
    return json.loads(Path(path).read_text(encoding='utf-8-sig'))

def selection_applied(candidate,state):
    return candidate.get('selected_fields')==state['consensus'] and (
        review_roles(candidate)!=('it',) or
        candidate.get('selection_sha256')==state['sha256'])


class Portal:
    def __init__(self, config, runner=None):
        self.config = portal_config(config)
        self.root = Path(config['root']).resolve()
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.store = Store(self.root/'portal.sqlite')
        self.store.recover()
        self.runner = runner or self._run

    def public_profiles(self):
        return [{'id': key, 'label': p['label'], 'organization': p['organization'],
                 'synthetic': p.get('mode') == 'synthetic_fixture', 'example_fields': p.get('example_fields', [])}
                for key, p in self.config['profiles'].items()]

    def notifications(self):
        """Read durable facts only; this endpoint never schedules model/database work."""
        tasks={t['id']:t for t in self.store.list()}
        events=[]
        for e in self.store.events():
            if e['task_id'] in tasks:events.append({**e,'id':'event:'+str(e['id'])})
        for tid,t in tasks.items():
            events.append(dict(id='created:'+tid,task_id=tid,kind='created',created=t['created'],
                message='新版本已建立，已保留上一版反馈' if t['revision']>1 else '报表需求已保存'))
            directory,_=self._paths(t)
            path=directory/'answers.sqlite'
            if path.exists():
                requirement=read(directory/'requirement.json')
                with sqlite3.connect(path) as db:
                    records=[json.loads(r[0]) for r in db.execute('SELECT record FROM requirement_answers ORDER BY id DESC LIMIT 100')]
                for r in records:
                    field=r.get('selection',{}).get('field_id')
                    label=next((f['label'] for f in requirement['fields'] if f['id']==field),'方案')
                    decision={'accepted':'选择已保存','rejected':'已打回，等待修订','needs_explanation':'已请求补充说明'}[r['decision']]
                    if r['decision']=='accepted':
                        decision=('已选 '+r['selection']['ref_id'].removeprefix('schema:u9:column:')) if field else '方案已确认'
                    events.append(dict(id='answer:'+tid+':'+str(r['id']),task_id=tid,
                        kind='feedback_returned' if r['decision']=='rejected' else 'feedback_saved',
                        created=datetime.fromisoformat(r['created_at'].replace('Z','+00:00')).timestamp(),
                        message=('财务' if r['role']=='finance' else 'IT')+' · '+label+'：'+decision))
            candidate=self._candidate(t)
            if candidate:
                selected=selection_summary(candidate,self._confirmation(t,candidate))
                if selected['complete']:
                    answers=[r for rows in selected['roles'].values() for r in rows.values()]
                    saved_at=max(datetime.fromisoformat(r['created_at'].replace('Z','+00:00')).timestamp() for r in answers)
                    events.append(dict(id='fields-complete:'+tid+':'+selected['sha256'],task_id=tid,
                        kind='fields_complete',created=saved_at,message='全部 '+str(len(candidate['fields']))+' 个字段已保存完成，可准备报表方案'))
        for e in events:
            t=tasks[e['task_id']];e.update(title=t['data']['title'],revision='r'+str(t['revision']),synthetic=t['data']['synthetic'])
        return sorted(events,key=lambda e:(e['created'],e['id']),reverse=True)[:100]

    def create(self, body, owner):
        allowed = {'profile_id', 'title', 'grain', 'fields', 'idempotency_key', 'parent_id', 'notes', 'excel_import'}
        if not isinstance(body, dict) or set(body)-allowed:
            raise ValueError('不支持的需求字段')
        profile_id = body['profile_id']
        if profile_id not in self.config['profiles']:
            raise ValueError('请选择已登记的数据来源')
        p = self.config['profiles'][profile_id]
        for name in ('title', 'grain', 'idempotency_key'):
            if not isinstance(body.get(name), str) or not 0 < len(body[name].strip()) <= 200:
                raise ValueError('请填写标题、明细粒度与请求标识')
        if not isinstance(body.get('fields'), list) or not 1 <= len(body['fields']) <= 30:
            raise ValueError('每次需要1至30个字段')
        for field in body['fields']:
            if (not isinstance(field, dict) or set(field) != {'id','label','meaning'} or
                    not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,60}', field.get('id', '')) or
                    any(not isinstance(field.get(k), str) or not 0 < len(field[k]) <= 500 for k in ('label','meaning'))):
                raise ValueError('字段格式无效')
        excel=body.get('excel_import')
        if excel is not None:
            if (self.config.get('workflow_mode')!='excel_it' or not isinstance(excel,dict)
                    or set(excel) not in ({'filename','sha256','sheet','query_fields'}, {'filename','sha256','sheet','query_fields','field_ids'})
                    or not isinstance(excel.get('sha256'),str) or not re.fullmatch('[0-9a-f]{64}',excel['sha256'])):
                raise ValueError('Excel来源记录无效')
            record_path=self.root/'imports'/(excel['sha256']+'.json')
            if not record_path.is_file():raise ValueError('Excel来源记录不存在')
            imported=read(record_path)
            sheet=next((s for s in imported['sheets'] if s.get('name')==excel['sheet']),None)
            selected=excel.get('field_ids')
            if selected is not None and (not isinstance(selected,list) or not selected
                    or any(not isinstance(x,str) for x in selected) or len(set(selected))!=len(selected)
                    or sheet is None or not set(selected).issubset({f['id'] for f in sheet['fields']})):
                raise ValueError('所选报表字段无效')
            expected=[f for f in sheet['fields'] if selected is None or f['id'] in selected] if sheet else []
            filename=excel['filename']
            if (not isinstance(filename,str) or not 1<=len(filename)<=200 or '/' in filename or '\\' in filename or not filename.lower().endswith('.xlsx')
                    or imported.get('sha256')!=excel['sha256']
                    or sheet is None or body['fields']!=expected):
                raise ValueError('Excel字段与来源记录不一致')
            queries=excel['query_fields']
            if (not isinstance(queries,list) or any(not isinstance(x,str) for x in queries)
                    or len(set(queries))!=len(queries) or not set(queries).issubset({f['id'] for f in body['fields']})):
                raise ValueError('查询字段无效')
        notes = body.get('notes', '')
        if not isinstance(notes, str) or len(notes) > 10000:
            raise ValueError('需求说明过长')
        if p.get('mode') == 'synthetic_fixture' and body['fields'] != p['example_fields']:
            raise ValueError('固定合成演示只支持预置字段；真实需求请选择企业来源')
        parent = self.store.get(body['parent_id']) if body.get('parent_id') else None
        if parent and parent['data']['profile_id'] != profile_id:
            raise ValueError('修订不能悄悄更换数据来源')
        identity = owner+':'+body['idempotency_key']
        digest = artifact_hash(body)
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            old = db.execute('SELECT id,request_hash FROM tasks WHERE create_key=?', (identity,)).fetchone()
            if old:
                if old['request_hash'] != digest:
                    raise ValueError('同一请求标识不能绑定不同需求')
                return self.summary(self.store.get(old['id']))
            if db.execute('SELECT COUNT(*) FROM tasks').fetchone()[0] >= self.config.get('max_tasks', 100):
                raise ValueError('任务数量达到本服务预算，请联系管理员归档')
            task_id = uuid.uuid4().hex
            report_id = parent['report_id'] if parent else 'html-'+task_id[:12]
            revision = db.execute('SELECT COALESCE(MAX(revision),0)+1 FROM tasks WHERE report_id=?', (report_id,)).fetchone()[0]
            directory = self.root/'tasks'/task_id
            directory.mkdir(parents=True, mode=0o700)
            prior_feedback = None
            guidance = [notes] if notes else []
            inherited_context = {'guidance':[], 'unknowns':[]}
            if parent:
                previous = self.detail(parent['id'],'admin')
                # Keep the input already carried into the parent, including
                # earlier revisions' original scoped feedback. New replies do
                # not supersede it merely by creating another revision.
                context_field = 'guidance' if self.config.get('workflow_mode')=='excel_it' else 'unknowns'
                inherited_context = {key:list(previous.get('requirement',{}).get(key,[]))
                                     for key in inherited_context}
                guidance = inherited_context[context_field] + guidance
                prior_feedback = {
                    'report_id':parent['report_id'],
                    'revision_id':'r'+str(parent['revision']),
                    'task_id':parent['id'],
                    'candidate_sha256':(previous['candidate'] or {}).get('sha256'),
                    'bundle_sha256':previous.get('bundle_sha256'),
                    'candidate_answers':previous.get('confirmation',{}).get('answers',[]) if previous.get('confirmation') else [],
                    'final_reviews':previous.get('final_reviews',[]),
                    'warning_answers':previous.get('warning_answers',[]),
                    'submissions':previous.get('submissions',[]),
                    'inherited_guidance':inherited_context['guidance'],
                    'inherited_unknowns':inherited_context['unknowns'],
                    'automatic_approval':False}
                source_context=self._parent_directive_context(parent,prior_feedback['candidate_sha256'],
                    records=prior_feedback['candidate_answers'])
                if source_context is not None:prior_feedback['directive_context']=source_context
                relevant=[{k:a[k] for k in ('report_id','revision_id','requirement_sha256',
                            'candidate_sha256','bundle_sha256','question_id','question_revision',
                            'question_text','scope','selection','delivery_scope','role','decision','notes','sha256')
                            if k in a}
                          for a in prior_feedback['candidate_answers']+prior_feedback['final_reviews']]
                relevant.extend({k:a.get(k) for k in ('role','warning_id','warning_text','answer',
                                                      'candidate_sha256','bundle_sha256')}
                                for a in prior_feedback['warning_answers'])
                if relevant:
                    text=json.dumps({**{k:prior_feedback[k] for k in ('report_id','revision_id','task_id',
                        'candidate_sha256','bundle_sha256')},
                        'previous_revision_feedback':relevant,'automatic_approval':False},ensure_ascii=False)
                    guidance.append(text)
                other_context = inherited_context['unknowns' if context_field=='guidance' else 'guidance']
                if len(json.dumps(guidance+other_context,ensure_ascii=False))>64000:
                    raise ValueError('历史反馈超过单次模型输入预算，请由操作员先整理本轮适用意见；原意见保留')
            requirement_context = ({'guidance':guidance,'unknowns':inherited_context['unknowns']}
                if self.config.get('workflow_mode')=='excel_it' else
                {'unknowns':guidance, **({'guidance':inherited_context['guidance']}
                                        if inherited_context['guidance'] else {})})
            requirement = load_requirement(dict(schema_version=1, report_id=report_id, revision_id='r'+str(revision),
                parent_revision_id=('r'+str(parent['revision'])) if parent else None, title=body['title'], grain=body['grain'],
                fields=body['fields'], scope={'organization': {'state':'confirmed','value':p['organization']}},
                parameters=[{'name':'org','type':'text'}], metrics=[],
                **requirement_context))
            if p.get('mode') == 'synthetic_fixture':
                from report_agent.requirements.demo import build_demo
                build_demo(directory/'synthetic-template')
                source = directory/'synthetic-template'
                runtime, index = source/'runtime.json', source/'index.json'
            else:
                runtime, index = Path(p['runtime']), Path(p['index'])
                if not runtime.is_file() or not index.is_file():
                    raise ValueError('管理员尚未完成该来源的只读配置')
            _write(directory/'requirement.json', requirement)
            if excel is not None:
                _write(directory/'excel-import.json',excel)
            if prior_feedback is not None:
                _write(directory/'previous-feedback.json',prior_feedback)
            job = dict(requirement=str(directory/'requirement.json'), index=str(index), runtime=str(runtime),
                confirmation_db=str(directory/'answers.sqlite'), output=str(directory/'runs'),
                parameters={'org':p['organization']}, scope_bindings={'org':'organization'},
                max_rows=min(int(p.get('max_rows', 200)), 1000), table_budget=20, max_schema_records=5000,
                presentation={'title':body['title'], 'columns':[{'name':f['id'],'label':f['label']} for f in body['fields']], 'charts':[]})
            if prior_feedback is not None:
                job['previous_feedback_file']=str(directory/'previous-feedback.json')
                job['previous_feedback_sha256']=hashlib.sha256((directory/'previous-feedback.json').read_bytes()).hexdigest()
            if excel is not None:
                job['presentation']['query_fields']=excel['query_fields']
                from .registered_report_preview import match_report_preview
                recipe=match_report_preview(p.get('registered_report_preview'),excel,requirement)
                if recipe:
                    job['registered_report_preview']=recipe
            for key in ('model','knowledge_db','semantic_scope_bindings','business_knowledge_context'):
                if key in p:
                    job[key] = p[key]
            if p.get('discovery_runtime'):job['discovery_runtime']=p['discovery_runtime']
            elif p.get('readonly_preview_scope'):job['readonly_preview_scope']=p['readonly_preview_scope']
            if self.config.get('workflow_mode') == 'excel_it':
                job['workflow_mode']='excel_it'
            _write(directory/'job.json', job)
            data = dict(profile_id=profile_id, title=body['title'], owner=owner, fields=body['fields'],
                synthetic=p.get('mode') == 'synthetic_fixture', parent_id=body.get('parent_id'), directory=str(directory))
            db.execute('INSERT INTO tasks VALUES(?,?,?,?,?,?,?,?)', (task_id, report_id, revision,
                json.dumps(data, ensure_ascii=False), 'draft', time.time(), identity, digest))
        return self.summary(self.store.get(task_id))

    def summary(self, task):
        status=task['status']
        candidate=self._candidate(task)
        if candidate and status not in {'queued','running','html_ready'}:
            selection=selection_summary(candidate,self._confirmation(task,candidate))
            if selection['returned_fields']:status='candidate_returned'
            elif selection['needs_explanation_fields']:status='candidate_needs_evidence'
            elif selection['conflicts']:status='candidate_conflict'
        stage='editing'
        _,root=self._paths(task)
        if (root/'status.json').exists():
            result=read(root/'status.json');bundle=result.get('bundle_sha256')
            if bundle and result.get('state')=='html_ready':
                stage='data_pending' if result.get('retrieval_status') in {
                    'not_retrieved','partial_columns_available','partial_columns_empty'} else 'generated'
                with self.store.connect() as db:
                    if candidate and db.execute('SELECT 1 FROM report_submissions WHERE task_id=? AND candidate_sha256=? AND bundle_sha256=?',(task['id'],candidate['sha256'],bundle)).fetchone():stage='user_review'
                    if any(json.loads(r[0]).get('decision')=='accepted' and json.loads(r[0]).get('bundle_sha256')==bundle for r in db.execute('SELECT record FROM final_reviews WHERE task_id=?',(task['id'],))):stage='complete'
        return {k: task[k] for k in ('id','report_id','created')} | {'status':status,'workflow_stage':stage,
            'revision':'r'+str(task['revision']), **{k:task['data'][k] for k in ('title','profile_id','synthetic','parent_id')}}

    def list_tasks(self):
        return [self.summary(t) for t in self.store.list()]

    def _paths(self, task):
        directory = Path(task['data']['directory'])
        return directory, directory/'runs'/task['report_id']/('r'+str(task['revision']))

    def _parent_directive_context(self,task,candidate_sha256,*,records=()):
        """Recover the exact saved parent, not today's possibly newer view."""
        if not isinstance(candidate_sha256,str) or not re.fullmatch('[a-f0-9]{64}',candidate_sha256):return None
        try:
            directory,root=self._paths(task)
            requirement=read(directory/'requirement.json')
            current=root/'candidate.json'
            candidate=read(current) if current.is_file() else None
            if not candidate or candidate.get('sha256')!=candidate_sha256:
                history=root/'candidate-history'/(candidate_sha256+'.json')
                candidate=read(history) if history.is_file() else None
            if candidate is None:return None
            if (candidate.get('sha256')!=artifact_hash(candidate) or candidate['sha256']!=candidate_sha256
                    or candidate.get('report_id')!=task['report_id']
                    or candidate.get('revision_id')!='r'+str(task['revision'])
                    or candidate.get('requirement_sha256')!=artifact_hash(requirement)):
                raise ValueError('Parent directive candidate binding mismatch')
            job=read(directory/'job.json')
            runtime=read((directory/str(job['runtime'])).resolve())
        except (KeyError,FileNotFoundError):
            return None
        from report_agent.requirements.workflow import _directive_runtime_projection
        context={'version':1,'requirement':requirement,'candidate':candidate,
                 'runtime':_directive_runtime_projection(runtime)}
        if records:
            recovered=self._legacy_directive_contexts(task,candidate,records,runtime,job)
            if recovered:context['field_directive_contexts']=recovered
        return context

    def _legacy_directive_contexts(self,task,candidate,records,runtime,job):
        """Recover old notes from task artifacts, without rewriting old answers.

        This is a technical recovery now, never a claim that an old answer
        captured today's identity. A global runtime needs a frozen same-lineage
        contract; a task-local runtime additionally needs its matching index.
        """
        from report_agent.requirements.report_directives import _original_answer
        from report_agent.requirements.generation import source_identity
        directory,root=self._paths(task);result={};unavailable=[]
        identity=source_identity(runtime);proofs=None
        def same_lineage(value,original):
            keys=('report_id','revision_id','requirement_sha256','index_hash','source_hashes')
            return all(key in original and value.get(key)==original[key] for key in keys)
        def registered_column(ref,resources):
            parts=ref.removeprefix('schema:u9:column:').split('.')
            if len(parts)!=3:return False
            matches=[resource for resource in resources
                if resource.get('schema')==parts[0] and resource.get('table')==parts[1]
                and any(column.get('name')==parts[2] for column in resource.get('columns',[]))]
            return len(matches)==1
        def contract_matches(value,original,ref):
            contract=value.get('query_contract',{})
            resources=contract.get('resources',[])
            return (bool(identity) and same_lineage(value,original) and resources
                and contract.get('source_id')==runtime['source_id']
                and contract.get('database')==runtime['database']
                and contract.get('source_identity')==identity
                and contract.get('source_identity_sha256')==artifact_hash(identity)
                and all(resource in runtime['resources'] for resource in resources)
                and registered_column(ref,resources))
        for record in records:
            if (not isinstance(record,dict) or record.get('decision')!='accepted'
                    or not isinstance(record.get('selection'),dict)
                    or not isinstance(record.get('notes'),str) or not record['notes'].strip()):continue
            fingerprint=record.get('sha256')
            if not isinstance(fingerprint,str) or not re.fullmatch('[a-f0-9]{64}',fingerprint):continue
            target=directory/'field-guidance-contexts'/(fingerprint+'.json')
            if target.is_file():
                raw=read(target)
                witness=_original_answer(record,raw,read(directory/'requirement.json'))
                if witness is not None:result[fingerprint]=witness
                continue
            origin=self._parent_directive_context(task,record.get('candidate_sha256'))
            if origin is None:
                unavailable.append({'answer_sha256':fingerprint,'reason':'exact_original_candidate_unavailable'});continue
            original=origin['candidate'];ref=record['selection'].get('ref_id')
            evidence=None
            if isinstance(ref,str) and registered_column(ref,runtime['resources']):
                if proofs is None:
                    proofs=[]
                    for source in [root/'candidate.json',*sorted((root/'candidate-history').glob('*.json'))]:
                        raw=source.read_bytes();value=json.loads(raw.decode('utf-8-sig'))
                        if value.get('sha256')==artifact_hash(value) and value.get('query_contract'):
                            proofs.append((hashlib.sha256(raw).hexdigest(),{
                                key:value[key] for key in ('report_id','revision_id','requirement_sha256',
                                    'index_hash','source_hashes','query_contract','sha256') if key in value}))
                for source_sha,value in proofs:
                    if contract_matches(value,original,ref):
                        evidence={'kind':'frozen_successor_query_contract','candidate_sha256':value['sha256'],
                            'artifact_sha256':source_sha};break
                if evidence is None:
                    runtime_path=(directory/str(job['runtime'])).resolve()
                    index_path=(directory/str(job.get('index',''))).resolve()
                    if (runtime_path.is_relative_to(directory.resolve()) and index_path.is_relative_to(directory.resolve())
                            and index_path.is_file()):
                        from report_agent.evidence.index import NormalizedEvidenceIndex
                        index=NormalizedEvidenceIndex.load(index_path)
                        known={row.ref_id:row for row in index.records}
                        row=original.get('schema_records',{}).get(ref,{})
                        if (original.get('index_hash')==index.index_hash
                                and original.get('source_hashes')==dict(index.source_hashes) and ref in known
                                and all(row.get(key)==getattr(known[ref],key) for key in ('ref_id','source','source_hash','name'))
                                and row.get('metadata_source_hash')==row.get('source_hash')
                                and row.get('verification_origin')=='live-u9-catalog'):
                            evidence={'kind':'task_local_runtime_and_index','index_sha256':index.index_hash,
                                'index_file_sha256':hashlib.sha256(index_path.read_bytes()).hexdigest()}
            if evidence is None:
                unavailable.append({'answer_sha256':fingerprint,'reason':'frozen_source_identity_unavailable'});continue
            raw={'version':1,'answer_sha256':fingerprint,'candidate':original,'runtime':origin['runtime']}
            raw['sha256']=artifact_hash(raw)
            witness=_original_answer(record,raw,origin['requirement'])
            if witness is None:
                unavailable.append({'answer_sha256':fingerprint,'reason':'original_answer_binding_invalid'});continue
            _write(target,raw)
            recovery={'version':1,'origin':'legacy_recovery','captured_at':datetime.now().astimezone().isoformat(),
                'answer_sha256':fingerprint,'original_candidate_sha256':original['sha256'],
                'source_context_sha256':raw['sha256'],'evidence_kind':evidence.pop('kind'),'evidence':evidence,
                'runtime_file_sha256':hashlib.sha256((directory/str(job['runtime'])).resolve().read_bytes()).hexdigest(),
                'automatic_business_approval':False,'claim':'recovered_from_saved_task_artifacts_not_captured_at_answer'}
            _write(target.with_suffix('.recovery.json'),recovery)
            result[fingerprint]=witness
        if unavailable:
            _write(root/'field-guidance-recovery.json',{'version':1,'owner':'framework_manager',
                'requires_company_answer':False,'unavailable':unavailable,'automatic_business_approval':False})
        return result

    def _ensure_previous_directive_context(self,task,job,directory):
        """Enrich an old snapshot in a new sidecar without rewriting originals."""
        if not job.get('previous_feedback_file') or job.get('previous_feedback_context_file'):return job
        source=(directory/str(job['previous_feedback_file'])).resolve()
        raw=source.read_bytes()
        if hashlib.sha256(raw).hexdigest()!=job.get('previous_feedback_sha256'):
            raise ValueError('Previous directive snapshot fingerprint changed')
        previous=json.loads(raw.decode('utf-8-sig'))
        if previous.get('directive_context') is not None:return job
        parent_id=task['data'].get('parent_id')
        if not parent_id:return job  # Generic CLI must provide its context explicitly.
        parent=self.store.get(parent_id)
        if (previous.get('report_id')!=parent['report_id'] or
                previous.get('revision_id')!='r'+str(parent['revision'])):
            raise ValueError('Previous directive parent identity mismatch')
        context=self._parent_directive_context(parent,previous.get('candidate_sha256'),
            records=previous.get('candidate_answers',[]))
        if context is None:raise ValueError('Manager must recover the exact parent directive context')
        context['snapshot_sha256']=hashlib.sha256(raw).hexdigest()
        target=directory/'previous-feedback-context.json'
        encoded=json.dumps(context,ensure_ascii=False,indent=2,allow_nan=False).encode('utf8')
        if target.exists():
            if target.read_bytes()!=encoded:raise ValueError('Existing parent directive context differs')
        else:_write(target,context)
        updated={**job,'previous_feedback_context_file':str(target),
                 'previous_feedback_context_sha256':hashlib.sha256(target.read_bytes()).hexdigest()}
        _write(directory/'job.json',updated)
        return updated

    def _candidate(self, task):
        _, root = self._paths(task)
        path = root/'candidate.json'
        if not path.exists():
            return None
        candidate = read(path)
        if candidate.get('sha256') != artifact_hash(candidate):
            raise ValueError('候选指纹不符')
        return candidate

    def _confirmation(self, task, candidate):
        directory, _ = self._paths(task)
        return ConfirmationStore(directory/'answers.sqlite').snapshot(task['report_id'], 'r'+str(task['revision']),
            candidate['requirement_sha256'], candidate['sha256'], {q['question_id']:q['revision'] for q in field_questions(candidate)})

    def detail(self, task_id, role):
        task = self.store.get(task_id)
        directory, root = self._paths(task)
        c = self._candidate(task)
        visible = None
        if c:
            visible = {k:c[k] for k in ('sha256','requirement_sha256','fields','joins','missing','planning_pending','questions','knowledge_conflicts','review_roles') if k in c}
            visible['knowledge_count'] = len(c.get('knowledge_entries', []))
            visible['column_options']=column_options(c)
            visible['selected_fields']=c.get('selected_fields',{})
            visible['selection_sha256']=c.get('selection_sha256')
            visible['field_recommendation']=c.get('field_recommendation')
            visible['parameter_values']=c.get('parameter_values',{})
            if self.config.get('workflow_mode')=='excel_it':
                from .field_refinement import replacement_fields
                visible['fields']=replacement_fields(root,c['fields'],selection_summary(c,self._confirmation(task,c)))
            if role in {'it','admin','operator'} or self.config.get('workflow_mode')=='excel_it':
                contract = c.get('query_contract') or {}
                visible['query_contract'] = {k:contract[k] for k in ('source_expression','source_id','database','columns','projection_expressions','required_predicates','required_joins','parameters','business_top','order_by','distinct') if k in contract}
            else:
                visible.pop('joins', None)
                visible['fields'] = [{'field_id':f['field_id'],'status':f.get('status','pending'),
                    'candidate_count':len(f.get('alternatives', [])),
                    'alternatives':[{k:a[k] for k in ('ref_id','table_ref','name','label') if k in a}
                                    for a in f.get('alternatives',[])]} for f in c.get('fields', [])]
        result = read(root/'status.json') if (root/'status.json').exists() else {}
        from report_agent.requirements.preview import preview_path as sample_path
        preview_path=sample_path(root,c,read(directory/'job.json').get('readonly_preview_scope')) if c else None
        preview=None
        if preview_path and preview_path.exists() and (role in {'it','admin'} or self.config.get('workflow_mode')=='excel_it'):
            from report_agent.requirements.workflow import _load_checked
            preview=_load_checked(preview_path)
        with self.store.connect() as db:
            reviews = [json.loads(r[0]) for r in db.execute('SELECT record FROM final_reviews WHERE task_id=? ORDER BY id', (task_id,))]
            submissions=[dict(r) for r in db.execute('SELECT * FROM report_submissions WHERE task_id=? ORDER BY id',(task_id,))]
            warning_answers=[dict(r) for r in db.execute('SELECT * FROM warning_answers WHERE task_id=? ORDER BY id',(task_id,))]
        requirement=read(directory/'requirement.json')
        from .diagnostics import field_diagnostics, planning_details
        issues=result.get('pending') or (c or {}).get('planning_pending',[])
        selection=selection_summary(c,self._confirmation(task,c)) if c else None
        report_conflicts=[]
        if selection and result.get('state')=='html_ready' and self.config.get('workflow_mode')=='excel_it':
            from .report_conflicts import public_report_conflicts
            try:
                _,_,conflicts,choices,_=self._report_conflict_context(task,c,selection,requirement,read(directory/'job.json'))
                report_conflicts=public_report_conflicts(conflicts,choices)
            except (OSError,ValueError):
                # A retired private recipe should not make historical snapshots inaccessible.
                pass
        # Keep structured field IDs from the current rejected attempt; renderers may
        # normalize public warning objects into text. Never reuse another candidate.
        if c and not c.get('query_contract'):
            issues=list(issues)+planning_details(root,requirement,c)
        diagnostics=field_diagnostics(requirement,c,issues)
        from .delivery_plan import build_delivery_plan
        return self.summary(task) | {'requirement':requirement, 'candidate':visible,'preview':preview,
            'delivery_plan':build_delivery_plan(requirement,c,selection['consensus']) if c else None,
            'field_diagnostics':diagnostics,
            'report_conflicts':report_conflicts,
            'bounded_raw_preview':bool(read(directory/'job.json').get('readonly_preview_scope')),
            'confirmation':self._confirmation(task,c) if c else None, 'jobs':self.store.jobs(task_id),
            'field_selection':selection,
            'pending':result.get('pending', []), 'delivery_scope':result.get('delivery_scope'),
            'technical_tasks':[{key:task[key] for key in ('kind','owner','requires_company_answer','error_type') if key in task}
                               for task in result.get('technical_tasks',[])],
            'retrieval_status':result.get('retrieval_status','not_verified'),'row_count':result.get('row_count'),
            'retrieval_diagnostic':result.get('retrieval_diagnostic'),
            'unretrieved_columns':result.get('unretrieved_columns',[]),
            'executed_at':result.get('executed_at'),
            'warning_delivery':bool(result.get('warning_delivery')),
            'submissions':submissions,
            'warning_questions':[{'id':artifact_hash({'warning':w}),'text':w if isinstance(w,str) else json.dumps(w,ensure_ascii=False,sort_keys=True)} for w in (result.get('pending') or (c or {}).get('planning_pending',[]))],
            'warning_answers':warning_answers,
            'bundle_sha256':result.get('bundle_sha256'), 'final_reviews':reviews,
            'report_url':'/report/'+task_id+'/index.html' if result.get('html') and
                (self.config.get('workflow_mode')!='excel_it' or result.get('state')=='html_ready') else None}

    def _report_conflict_context(self,task,candidate,selection,requirement,job):
        from .registered_report_preview import current_report_preview
        from .report_conflicts import build_report_conflicts
        from .saved_source_lookups import load_saved_source_lookups

        directory,_=self._paths(task)
        profile=self.config['profiles'][task['data']['profile_id']]
        recipe=current_report_preview(profile.get('registered_report_preview'),directory,requirement,job)
        book=load_saved_source_lookups(profile.get('saved_source_lookups'),requirement)
        has_guidance=any(record.get('notes','').strip()
                         for role in selection['roles'].values() for record in role.values())
        conflicts=[] if has_guidance else build_report_conflicts(book,recipe,requirement,selection['consensus'])
        choices,version=self.store.report_conflict_state(task['id'],candidate['sha256'],selection['sha256']) if conflicts else ({},0)
        return recipe,book,conflicts,choices,version

    def resolve_report_conflict(self,task_id,body,username):
        if self.config.get('workflow_mode')!='excel_it':
            raise ValueError('Excel workflow required')
        task=self.store.get(task_id)
        directory,root=self._paths(task)
        with _lock(root/'workflow.lock'):
            task=self.store.get(task_id)
            candidate=self._candidate(task)
            status=read(root/'status.json')
            selection=selection_summary(candidate,self._confirmation(task,candidate))
            if (task['status'] in {'queued','running'} or status.get('state')!='html_ready'
                    or not status.get('bundle_sha256') or body.get('bundle_sha256')!=status['bundle_sha256']
                    or body.get('candidate_sha256')!=candidate['sha256']
                    or body.get('selection_sha256')!=selection['sha256']):
                return {'saved':False,'message':'报表已更新或正在生成，请刷新后再选择处理口径。'}
            _,_,conflicts,choices,_=self._report_conflict_context(
                task,candidate,selection,read(directory/'requirement.json'),read(directory/'job.json'))
            conflict=next((c for c in conflicts if c['id']==body.get('conflict_id')),None)
            option=body.get('option_id')
            key=body.get('idempotency_key')
            if (not conflict or not isinstance(option,str) or option not in {item['id'] for item in conflict['options']}
                    or not isinstance(key,str) or not 0<len(key)<=200):
                return {'saved':False,'message':'当前方案没有这个处理选项，请刷新报表。'}
            if choices.get(conflict['id'])!=option:
                self.store.save_report_conflict_choice(task_id,candidate['sha256'],selection['sha256'],
                                                       conflict['id'],option,username,key)
            try:
                job=self.enqueue(task_id,'generate',username)
            except ValueError:
                return {'saved':True,'queued':False,'message':'处理口径已保存，稍后可点击「生成 HTML」继续。'}
        queued=job['state'] in {'queued','running'}
        return {**job,'saved':True,'queued':queued,
                'message':'处理口径已保存，正在重新生成报表。' if queued else '处理口径已保存，可查看当前报表。'}

    def submit_report(self,task_id,body,account):
        if self.config.get('workflow_mode')!='excel_it':raise ValueError('Excel workflow required')
        task=self.store.get(task_id);candidate=self._candidate(task);_,root=self._paths(task)
        status=read(root/'status.json');selected=selection_summary(candidate,self._confirmation(task,candidate))
        if (status.get('state')!='html_ready' or not selected['complete'] or not selection_applied(candidate,selected)
                or body.get('candidate_sha256')!=candidate['sha256'] or not status.get('bundle_sha256')
                or body.get('bundle_sha256')!=status['bundle_sha256']):raise ValueError('Report changed or fields not applied')
        if status.get('retrieval_status') not in {'rows_available','query_executed_empty'}:
            raise ValueError('Only an executed report with all saved columns can be submitted')
        key=body.get('idempotency_key')
        if not isinstance(key,str) or not 0<len(key)<=200:raise ValueError('Submission key required')
        values=(task_id,candidate['sha256'],status['bundle_sha256'],account['reviewer'])
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            old=db.execute('SELECT task_id,candidate_sha256,bundle_sha256,reviewer FROM report_submissions WHERE request_key=?',(key,)).fetchone()
            if old and tuple(old)!=values:raise ValueError('Submission key conflict')
            if not old:
                db.execute('INSERT INTO report_submissions(task_id,candidate_sha256,bundle_sha256,reviewer,created,request_key) VALUES(?,?,?,?,?,?)',(*values,time.time(),key))
                self.store.event(db,task_id,'submitted_for_review','报表已提交，等待用户检查')
        return {'saved':True,'bundle_sha256':status['bundle_sha256'],'business_approved':False}

    def answer_warning(self,task_id,body,account,username):
        task=self.store.get(task_id);candidate=self._candidate(task);_,root=self._paths(task)
        status=read(root/'status.json') if (root/'status.json').exists() else {}
        if not candidate or body.get('candidate_sha256')!=candidate['sha256'] or body.get('bundle_sha256')!=status.get('bundle_sha256'):
            raise ValueError('Report changed; refresh before replying')
        warnings=status.get('pending') or candidate.get('planning_pending',[])
        matches=[w for w in warnings if artifact_hash({'warning':w})==body.get('warning_id')]
        if not matches:raise ValueError('Warning not in current report')
        role=body.get('role');answer=body.get('answer');key=body.get('idempotency_key')
        if role not in {'it','finance'} or not isinstance(answer,str) or not 0<len(answer.strip())<=10000:
            raise ValueError('Role and answer required')
        if not isinstance(key,str) or not 0<len(key)<=200:raise ValueError('Request key required')
        w=matches[0];text=w if isinstance(w,str) else json.dumps(w,ensure_ascii=False,sort_keys=True)
        values=(task_id,candidate['sha256'],status.get('bundle_sha256') or '',body['warning_id'],text,role,username,account['reviewer'],answer.strip())
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            old=db.execute('SELECT * FROM warning_answers WHERE request_key=?',(key,)).fetchone()
            if old and tuple(old[k] for k in ('task_id','candidate_sha256','bundle_sha256','warning_id','warning_text','role','actor','reviewer','answer'))!=values:raise ValueError('Reply request key conflict')
            if not old:
                cursor=db.execute('INSERT INTO warning_answers(task_id,candidate_sha256,bundle_sha256,warning_id,warning_text,role,actor,reviewer,answer,created,request_key) VALUES(?,?,?,?,?,?,?,?,?,?,?)',(*values,time.time(),key))
                record_id=cursor.lastrowid
                self.store.event(db,task_id,'warning_answer_saved',account['reviewer']+' 已回复待确认项')
            else:record_id=old['id']
        return {'saved':True,'record_id':record_id,'business_approved':False}

    def final_review(self, task_id, body, account):
        task = self.store.get(task_id)
        directory, _ = self._paths(task)
        it_only=read(directory/'job.json').get('workflow_mode')=='excel_it'
        if account['role'] not in ({'operator','finance','it','admin'} if it_only else {'finance','it'}):
            raise ValueError('当前账号不能提交最终验收')
        if body.get('decision')=='accepted' and self.summary(task)['status'] in {'candidate_returned','candidate_needs_evidence','candidate_conflict'}:
            raise ValueError('候选已被退回或存在未解决选择，请先修订，不能作为最终验收通过')
        _, root = self._paths(task)
        status = read(root/'status.json')
        if status.get('state') != 'html_ready':
            raise ValueError('请在实际报表生成后提交最终验收，候选意见请使用候选表单')
        if it_only and body.get('decision')=='accepted':
            c=self._candidate(task)
            selected=selection_summary(c,self._confirmation(task,c))
            if (not selected['complete'] or not selection_applied(c,selected)
                    or any(m.get('code')!='semantic_confirmation_pending' for m in c.get('missing',[]))
                    or 'report' not in self._confirmation(task,c)['approved_scopes'].get('it',[])
                    or c.get('planning_pending') or status.get('pending')
                    or status.get('delivery_scope')!='full'):
                raise ValueError('字段或交付仍有待确认事项')
        if body.get('bundle_sha256') != status.get('bundle_sha256') or not status.get('bundle_sha256'):
            raise ValueError('报表版本变化，请刷新后填写')
        if body.get('decision') not in {'accepted','rejected','needs_explanation'} or not isinstance(body.get('notes'),str) or len(body['notes'])>10000:
            raise ValueError('验收内容不符')
        key = body['idempotency_key']
        if not isinstance(key,str) or not 0<len(key)<=200:
            raise ValueError('验收请求标识无效')
        value = {'task_id':task_id,'role':account['role'],'reviewer':account['reviewer'],
            'decision':body['decision'],'notes':body['notes'],'bundle_sha256':status['bundle_sha256'],
            'candidate_sha256':self._candidate(task)['sha256'], 'delivery_scope':status['delivery_scope'],
            'synthetic':task['data']['synthetic']}
        value['sha256'] = artifact_hash(value)
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            old = db.execute('SELECT record FROM final_reviews WHERE idempotency_key=?',(key,)).fetchone()
            if old and json.loads(old[0]) != value:
                raise ValueError('验收请求标识冲突')
            db.execute('INSERT OR IGNORE INTO final_reviews(idempotency_key,task_id,record) VALUES(?,?,?)',(key,task_id,json.dumps(value,ensure_ascii=False)))
            if not old:
                result_label={'accepted':'本版范围可以接受','rejected':'有问题，需要修改',
                              'needs_explanation':'还不能判断，需要说明'}[body['decision']]
                self.store.event(db,task_id,'final_feedback',({'finance':'财务','it':'IT','operator':'成员','admin':'管理员'}[account['role']])+
                                 '验收意见已保存：'+result_label)
        return {'saved':True,'sha256':value['sha256']}

    def answer(self, task_id, body, account):
        task=self.store.get(task_id);_,root=self._paths(task)
        root.mkdir(parents=True,exist_ok=True)
        # Capture the exact candidate and source in the same operation as the
        # accepted answer; a later generation cannot substitute today's source.
        with _lock(root/'workflow.lock'):
            result=self._answer_locked(task_id,body,account)
            if self.config.get('workflow_mode')=='excel_it' and result['decision']=='rejected' and body.get('field_id'):
                candidate=self._candidate(task)
                field=body['field_id']
                evidence=root/'field-rejections'/(result['sha256']+'.json')
                if not evidence.exists():
                    before=selection_summary(candidate,self._confirmation(task,candidate))
                    current=before['roles']['it'].get(field)
                    if current and current['sha256']==result['sha256']:
                        excluded=set()
                        for path in (root/'field-rejections').glob('*.json'):
                            prior=read(path)
                            if prior['field_id']==field:
                                excluded.update(prior['excluded_refs'])
                                from .field_refinement import result_path
                                response=result_path(root,prior['answer_sha256'])
                                if response.is_file():
                                    excluded.update(row['ref_id'] for row in read(response)['alternatives'])
                        options=next(f['alternatives'] for f in candidate['fields'] if f['field_id']==field)
                        ref=body.get('rejected_ref_id')
                        if ref in {r['ref_id'] for r in options}:
                            excluded.add(ref)
                        else:
                            excluded.update(r['ref_id'] for r in options)
                        _write(evidence,{'answer_sha256':result['sha256'],'field_id':field,'excluded_refs':sorted(excluded)})
                if evidence.exists():
                    try:self.store.enqueue(task_id,'alternatives',result['sha256'],self.config.get('queue_limit',8))
                    except ValueError:
                        _write(self.root/'deferred-refinements'/(result['sha256']+'.json'),
                               {'task_id':task_id,'answer_sha256':result['sha256']})
                        with self.store.connect() as db:
                            self.store.event(db,task_id,'refinement_pending','已保存退回，队列暂满；后台将在有空位时重搜。')
            return result

    def _answer_locked(self, task_id, body, account):
        if self.config.get('workflow_mode')=='excel_it' and account['role'] in {'operator','finance','it','admin'}:
            # 'it' is the existing shared mapping/plan scope, not the author's identity.
            # Keep the authenticated reviewer's name on every append-only answer.
            account={**account,'role':'it'}
        if account['role'] not in {'finance','it'}:
            raise ValueError('请使用独立财务或IT账号填写，管理员不能代替角色批准')
        task = self.store.get(task_id)
        candidate = self._candidate(task)
        if not candidate or body.get('candidate_sha256') != candidate['sha256']:
            raise ValueError('候选已变化，请刷新后对本版本填写')
        role = account['role']
        if role not in review_roles(candidate):
            raise ValueError('本工作流只允许IT确认候选')
        body=dict(body)
        if 'manual_field' in body:
            if role!='it' or 'field_id' not in body or not isinstance(body['manual_field'],str) or not 0<len(body['manual_field'])<=500:
                raise ValueError('手工物理字段格式无效')
            raw=body['manual_field']
            matches=[o for o in column_options(candidate) if o['verified_in_database'] and
                     raw.strip().casefold() in {o['ref_id'].casefold(),(o['table']+'.'+o['name']).casefold(),'.'.join((o['table']+'.'+o['name']).split('.')[-3:]).casefold()}]
            if not isinstance(body.get('notes'),str):raise ValueError('意见格式无效')
            body['notes']+='\n手工字段原文：'+raw
            if len(matches)==1:body['ref_id']=matches[0]['ref_id']
            else:body.update(ref_id=None,decision='needs_explanation')
        selection=None
        if 'field_id' in body:
            field=body['field_id']
            if field not in {f['field_id'] for f in candidate['fields']}:
                raise ValueError('业务字段不存在')
            ref=body.get('ref_id')
            if body.get('decision')=='accepted':
                if ref not in {o['ref_id'] for o in column_options(candidate)}:
                    raise ValueError('选择的字段不在本版本候选中')
            elif ref is not None:
                raise ValueError('需要说明或没有合适选项时不绑定物理字段')
            selection={'field_id':field,'ref_id':ref}
            question=next(q for q in field_questions(candidate) if q['question_id']=='field-'+field+'-'+role)
        else:
            question = next(q for q in candidate['questions'] if q['role'] == role and q['scope']=='report')
            if body.get('decision')=='accepted':
                selection_state=selection_summary(candidate,self._confirmation(task,candidate))
                if (not selection_state['complete'] or not selection_applied(candidate,selection_state)
                        or not candidate.get('query_contract')):
                    raise ValueError('请先完成IT字段选择并应用方案，再确认整体方案' if review_roles(candidate)==('it',) else '请先完成双方字段选择并应用方案，再确认整体方案')
                selected=selection_state['roles'][role]
                if any(f['field_id'] not in selected or selected[f['field_id']]['decision']!='accepted'
                       for f in candidate['fields']):
                    raise ValueError('请先逐字段选择并保存，再确认整体方案')
        if not isinstance(body.get('notes'),str) or len(body['notes']) > 10000:
            raise ValueError('意见过长')
        directory, _ = self._paths(task)
        source_context=None
        if selection is not None and body['decision']=='accepted' and body['notes'].strip():
            source_context=self._parent_directive_context(task,candidate['sha256'])
        record=ConfirmationStore(directory/'answers.sqlite').append_answer(task['report_id'], 'r'+str(task['revision']),
            candidate['requirement_sha256'], candidate['sha256'], question['question_id'], question['revision'], role,
            account['reviewer'], body['decision'], body['notes'], [question['scope']], body['idempotency_key'],selection=selection)
        if source_context is not None:
            context={'version':1,'answer_sha256':record['sha256'],
                'candidate':source_context['candidate'],'runtime':source_context['runtime']}
            context['sha256']=artifact_hash(context)
            target=directory/'field-guidance-contexts'/(record['sha256']+'.json')
            encoded=json.dumps(context,ensure_ascii=False,indent=2,allow_nan=False).encode('utf8')
            if target.exists():
                if target.read_bytes().replace(b'\r\n',b'\n')!=encoded:
                    raise ValueError('Saved field directive source context changed')
            else:_write(target,context)
        return record

    def save_plan_guidance(self,task_id,body,account):
        if account['role'] not in {'it','finance','operator','admin'} or self.config.get('workflow_mode')!='excel_it':
            raise ValueError('IT-only plan guidance')
        task=self.store.get(task_id);candidate=self._candidate(task)
        if not candidate or candidate['sha256']!=body.get('candidate_sha256'):
            raise ValueError('Candidate changed; refresh')
        notes=body.get('notes')
        if not isinstance(notes,str) or not notes.strip() or len(notes)>6000:
            raise ValueError('Explicit IT guidance required within budget')
        selected=selection_summary(candidate,self._confirmation(task,candidate))
        if not selected['complete']:raise ValueError('Save field selections first')
        field=candidate['fields'][0]['field_id'];record=selected['roles']['it'][field]
        combined=record['notes']+'\nIT取数方案补充：'+notes.strip()
        return self.answer(task_id,dict(candidate_sha256=candidate['sha256'],field_id=field,
            ref_id=record['selection']['ref_id'],decision='accepted',notes=combined,
            idempotency_key=body['idempotency_key']),account)

    def enqueue(self, task_id, action, owner):
        if action not in {'prepare','generate','preview'}:
            raise ValueError('不支持的操作')
        task = self.store.get(task_id)
        candidate = self._candidate(task)
        if (action=='prepare' and candidate and self.config.get('workflow_mode')=='excel_it'
                and task['status'] not in {'queued','running'}):
            # An explicit prepare request can recover one failed pure ranking
            # invocation. Never replay an in-progress call or discard evidence.
            if not self._confirmation(task,candidate).get('current_answers'):
                from .recovery import retry_recommendation
                _,root=self._paths(task)
                candidate=retry_recommendation(candidate,root) or candidate
        if action=='preview':
            if self.config.get('workflow_mode')!='excel_it' or not candidate:
                raise ValueError('IT Excel candidate required')
            selected=selection_summary(candidate,self._confirmation(task,candidate))
            directory,_=self._paths(task)
            if not selected['complete'] or not selection_applied(candidate,selected) or (candidate.get('planning_pending') and not read(directory/'job.json').get('readonly_preview_scope')):
                raise ValueError('Apply confirmed fields and resolve plan scope before sample query')
        if action == 'generate':
            if not candidate:
                raise ValueError('请先生成候选')
            confirmation = self._confirmation(task, candidate)
            selected=selection_summary(candidate,confirmation)
            if not selected['complete'] and not (self.config.get('workflow_mode')=='excel_it' and selected['consensus']):
                raise ValueError('IT需逐字段保存选择；待说明的字段不能用于生成' if review_roles(candidate)==('it',) else '财务和IT需逐字段选择一致；冲突或待说明的字段不能用于生成')
            if not selection_applied(candidate,selected) and self.config.get('workflow_mode')!='excel_it':
                raise ValueError('请先应用所选字段并准备方案，再确认和生成')
            if self.config.get('workflow_mode')!='excel_it' and not all('report' in confirmation['approved_scopes'][r] for r in review_roles(candidate)):
                raise ValueError('请等待IT确认本版本' if review_roles(candidate)==('it',) else '请等待财务和IT分别确认本版本')
        binding=candidate['sha256'] if candidate else 'draft'
        if candidate and action=='prepare' and candidate.get('selected_fields'):
            from .resolution import POLICY
            binding+=':'+POLICY
        if not candidate and action=='prepare':
            configuration=read(self._paths(task)[0]/'job.json')
            discovery=configuration.get('discovery_runtime')
            if discovery:
                binding+=':'+artifact_hash(read(Path(discovery)))
        if action=='generate' and self.config.get('workflow_mode')=='excel_it':
            binding+=':'+hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
            binding+=':'+artifact_hash(self._confirmation(task,candidate)['approved_scopes'])
            binding+=':'+selected['sha256']
            from report_agent.presentation import html_report
            binding+=':'+hashlib.sha256(Path(html_report.__file__).read_bytes()).hexdigest()
            from report_agent.requirements import preview,grouped_preview,partial_preview
            binding+=':'+hashlib.sha256(b''.join(Path(module.__file__).read_bytes()
                for module in (preview,grouped_preview,partial_preview))).hexdigest()
            directory,root=self._paths(task)
            config=read(directory/'job.json');requirement=read(directory/'requirement.json')
            recipe,book,conflicts,_,decision_version=self._report_conflict_context(task,candidate,selected,requirement,config)
            if recipe:binding+=':'+recipe['sha256']
            if book:binding+=':'+book['sha256']
            if conflicts:binding+=':conflicts:'+str(decision_version)
            binding+=':'+artifact_hash(config.get('sample_scope_evidence') or {})
            draft=partial_preview.load_planning_draft(root,requirement,candidate)
            if draft:binding+=':'+draft['sha256']
        if action=='preview':
            binding+=':'+artifact_hash(read(self._paths(task)[0]/'job.json').get('readonly_preview_scope') or {})
        if candidate and action=='prepare':
            selected=selection_summary(candidate,self._confirmation(task,candidate))
            if not selected['complete'] and not (self.config.get('workflow_mode')=='excel_it'
                    and not candidate.get('field_recommendation') and not candidate.get('selected_fields')):
                raise ValueError('请先由IT逐字段保存选择，再应用方案' if review_roles(candidate)==('it',) else '请先由财务和IT逐字段保存一致选择，再应用方案')
            binding+=':'+selected['sha256']
            if self.config.get('workflow_mode')=='excel_it':
                from .resolution import POLICY
                binding+=':'+POLICY
        return self.store.enqueue(task_id, action, binding, self.config.get('queue_limit', 8))

    def _run(self, task, stage):
        directory, _ = self._paths(task)
        job=read(directory/'job.json')
        if stage in {'prepare','generate','all'}:
            job=self._ensure_previous_directive_context(task,job,directory)
        if stage=='prepare' and job.get('discovery_runtime') and not (directory/'discovery'/'runtime.json').exists():
            from .discovery import discover
            result=discover(job,read(directory/'requirement.json'),directory/'discovery')
            job.update(index=result['index'],runtime=result['runtime']);job.pop('readonly_preview_scope',None)
            _write(directory/'job.json',job)
        elif job.get('discovery_runtime') and (directory/'discovery'/'runtime.json').exists():
            job.update(index=str(directory/'discovery'/'index.json'),runtime=job.get('relationship_runtime') or str(directory/'discovery'/'runtime.json'));job.pop('readonly_preview_scope',None);_write(directory/'job.json',job)
        candidate=self._candidate(task)
        if candidate and stage in {'prepare','generate','all'}:
            from report_agent.requirements.workflow import _refresh_report_directives
            _,root=self._paths(task)
            with _lock(root/'workflow.lock'):
                candidate=self._candidate(task)
                confirmation=self._confirmation(task,candidate)
                self._parent_directive_context(task,candidate['sha256'],records=[
                    *candidate.get('field_selection_evidence',[]),*confirmation.get('current_answers',[])])
                candidate=_refresh_report_directives(job,lambda key:(directory/str(job[key])).resolve(),root,
                    read(directory/'requirement.json'),candidate,root/'candidate.json',
                    confirmation=confirmation)
        if candidate and stage in {'generate','all'} and self.config.get('workflow_mode')=='excel_it':
            selected=selection_summary(candidate,self._confirmation(task,candidate))
            recipe,book,conflicts,_,_=self._report_conflict_context(
                task,candidate,selected,read(directory/'requirement.json'),job)
            registered_sources={ref.casefold() for ref in (book or {}).get('fields',{})}
            lookup_needed=(not candidate.get('query_contract') or candidate.get('planning_pending')) and any(
                ref.casefold() in registered_sources for ref in selected['consensus'].values())
            if selected['consensus'] and (not selected['complete'] or recipe or lookup_needed or conflicts):
                return self._generate_confirmed_subset(task,job,candidate,selected)
            from .delivery_plan import persist_delivery_plan
            _,root=self._paths(task)
            persist_delivery_plan(root,read(directory/'requirement.json'),candidate,selected['consensus'])
            unresolved_technical_plan=(job.get('discovery_runtime') and candidate.get('planning_pending') and not candidate.get('execution_resolution'))
            from report_agent.requirements.partial_preview import load_planning_draft
            saved_draft=selection_applied(candidate,selected) and load_planning_draft(
                root,read(directory/'requirement.json'),candidate)
            if selected['complete'] and (not selection_applied(candidate,selected)
                    or (not candidate.get('query_contract') and not saved_draft) or unresolved_technical_plan):
                # One server-owned prepare before delivery. Browser polling or
                # a direct API request cannot silently skip technical planning.
                self._run(task,'prepare')
                job=read(directory/'job.json');candidate=self._candidate(task)
            persist_delivery_plan(root,read(directory/'requirement.json'),candidate,selected['consensus'])
        if job.get('sample_scope_evidence'):
            from .sample_scope import verified_sample_scope
            job['readonly_preview_scope']=verified_sample_scope(job,read(directory/'requirement.json'),read(job['runtime']))
            _write(directory/'job.json',job)
        if stage=='preview':
            selected=selection_summary(candidate,self._confirmation(task,candidate))
            if not selected['complete'] or not selection_applied(candidate,selected):
                raise ValueError('Preview selection changed')
            from report_agent.requirements.preview import preview_candidate
            _,root=self._paths(task);job=read(directory/'job.json')
            preview_candidate(candidate,read(directory/'requirement.json'),read(job['runtime']),job['parameters'],root,
                              scope_policy=job.get('readonly_preview_scope'))
            return {'state':'preview_ready'}
        if candidate and stage!='prepare':
            current=selection_summary(candidate,self._confirmation(task,candidate))
            if not current['complete'] or (not selection_applied(candidate,current) and self.config.get('workflow_mode')!='excel_it'):
                state=('candidate_returned' if current['returned_fields'] else
                       'candidate_needs_evidence' if current['needs_explanation_fields'] else
                       'candidate_conflict' if current['conflicts'] else 'awaiting_confirmation')
                return {'state':state}
        if candidate and stage in {'generate','all'} and self.config.get('workflow_mode')=='excel_it':
            confirmation=self._confirmation(task,candidate)
            current=selection_summary(candidate,confirmation)
            if not selection_applied(candidate,current) or candidate.get('planning_pending') or 'report' not in confirmation['approved_scopes'].get('it',[]):
                # Delivery is not approval. Use only the existing bounded, validated
                # proposal and private scope fence; never remove pending predicates.
                from report_agent.requirements.preview import preview_with_timeout_recovery as preview_candidate
                from report_agent.requirements.partial_preview import preview_available_fields
                from report_agent.requirements.technical_preview import valid_preview_proof
                from report_agent.requirements.workflow import _render_state
                from .diagnostics import execution_diagnostic, planning_details, retrieval_diagnostic
                job=read(directory/'job.json');_,root=self._paths(task)
                requirement=read(directory/'requirement.json')
                if not job.get('readonly_preview_scope') and selection_applied(candidate,current):
                    from .sample_scope import measure_flat_sample_scope,verified_sample_scope
                    try:
                        evidence=measure_flat_sample_scope(job,requirement,read(job['runtime']),candidate,root)
                        if evidence:
                            job['sample_scope_evidence']=evidence
                            job['readonly_preview_scope']=verified_sample_scope(job,requirement,read(job['runtime']))
                            _write(directory/'job.json',job)
                    except Exception as exc:
                        _write(root/'sample-scope-diagnostic.json',{'error_type':type(exc).__name__})
                resolved=bool(candidate.get('execution_resolution'))
                mapping_confirmed=current['complete'] and selection_applied(candidate,current)
                warnings=list(candidate.get('planning_pending',[]))+[
                    w for w in candidate.get('missing',[]) if not (mapping_confirmed and isinstance(w,dict) and w.get('code')=='semantic_confirmation_pending')]
                if job.get('sample_scope_evidence'):
                    warnings=([] if resolved else ['样本组织范围已按只读实测依据限定为 '+str(job['parameters']['org'])+'；字段业务口径与最终验收仍待核对。'])+[
                        w for w in warnings if not (isinstance(w,str) and '组织' in w and ('@org' in w or 'orgCode' in w))]
                snapshot=None;diagnostic=None
                needs_scoped_recovery=(not candidate.get('query_contract') or
                    (candidate.get('planning_pending') and not job.get('readonly_preview_scope')
                     and not valid_preview_proof(candidate)))
                if mapping_confirmed and needs_scoped_recovery:
                    warnings.extend(planning_details(root,requirement,candidate))
                try:
                    if not mapping_confirmed:
                        diagnostic=retrieval_diagnostic('projection_binding_invalid')
                    elif needs_scoped_recovery:
                        recovery=preview_available_fields(root,requirement,candidate,read(job['runtime']),job['parameters'])
                        snapshot=recovery['snapshot']
                        warnings.extend(recovery.get('field_issues',[]))
                        diagnostic=retrieval_diagnostic(recovery['code'])
                        if recovery.get('reason'):
                            diagnostic['message']=recovery['reason']+'。'+diagnostic['message']
                    else:
                        sample=preview_candidate(candidate,requirement,read(job['runtime']),job['parameters'],root,
                                                 scope_policy=job.get('readonly_preview_scope'))
                        snapshot={**sample['snapshot'],'complete':False}
                        snapshot['sha256']=artifact_hash(snapshot)
                        if sample.get('performance_recovery'):
                            warnings.append('原预览查询超时，现仅展示1行真实小样本；原失败已保留，不能作为全量报表。')
                            _write(root/'sample-performance-recovery.json',sample['performance_recovery'])
                        if not resolved:warnings.append('当前仅展示最多20行真实样本，不代表完整数据；最终验收尚未提交。')
                except Exception as exc:
                    diagnostic=execution_diagnostic(exc)
                    _write(root/'warning-delivery-diagnostic.json',{'error_type':type(exc).__name__,
                        'diagnostic':diagnostic['code'],'has_query_contract':bool(candidate.get('query_contract'))})
                if diagnostic:
                    warnings.append(diagnostic)
                presentation=dict(job.get('presentation') or {},title=task['data'].get('title',requirement.get('title','报表')),
                    report_id=requirement['report_id'],revision_id=requirement['revision_id'],scope=requirement['scope'],
                    columns=[{'name':f['id'],'label':f['label']} for f in requirement['fields']])
                with _lock(root/'workflow.lock'):
                    latest=self._candidate(task)
                    if latest['sha256']!=candidate['sha256']:
                        raise ValueError('Candidate changed during read-only preview; original snapshot retained')
                    if selection_summary(latest,self._confirmation(task,latest))['sha256']!=current['sha256']:
                        raise ValueError('Field guidance changed during read-only preview; original snapshot retained')
                    result=_render_state(root,presentation,snapshot,warnings,'html_ready',root/'candidate.json')
                    result.update(warning_delivery=True,retrieval_diagnostic=diagnostic)
                    _write(root/'status.json',result)
                return result
        if candidate and stage=='prepare':
            _,root=self._paths(task)
            with _lock(root/'workflow.lock'):
                candidate=self._candidate(task)
                confirmation=self._confirmation(task,candidate)
                selected=selection_summary(candidate,confirmation)
                if selected['complete'] and (candidate.get('selected_fields')!=selected['consensus'] or
                        candidate.get('selection_sha256')!=selected['sha256']):
                    _write(root/'candidate-history'/(candidate['sha256']+'.json'),candidate)
                    candidate={**candidate,'selected_fields':selected['consensus'],'selection_sha256':selected['sha256'],
                        'field_selection_evidence':[r for role in selected['roles'].values() for r in role.values()]}
                    candidate['missing']=[m for m in candidate.get('missing',[]) if not
                        (isinstance(m,dict) and m.get('code')=='field_mapping_missing' and m.get('field_id') in selected['consensus'])]
                    candidate['fields']=[dict(f,status='selected') if f['field_id'] in selected['consensus'] else f
                                         for f in candidate['fields']]
                    candidate.pop('query_contract',None);candidate.pop('planning_pending',None)
                    candidate.pop('execution_resolution',None);candidate.pop('selection_resolution_policy',None)
                    candidate['sha256']=artifact_hash(candidate)
                    _write(root/'candidate.json',candidate)
                if selected['complete'] and self.config.get('workflow_mode')=='excel_it' and job.get('discovery_runtime'):
                    from .resolution import resolve_saved_selection
                    try:
                        from report_agent.requirements.workflow import _refresh_report_directives
                        candidate=_refresh_report_directives(job,lambda key:(directory/str(job[key])).resolve(),root,
                            read(directory/'requirement.json'),candidate,root/'candidate.json',
                            confirmation=confirmation)
                        resolve_saved_selection(job,read(directory/'requirement.json'),candidate,directory,root)
                        candidate=self._candidate(task)
                    except Exception as exc:
                        _write(root/'selection-resolution-diagnostic.json',{'error_type':type(exc).__name__})
        # Native SQL planning starts only after actual field choices, not before.
        if not task['data']['synthetic'] and not (candidate or {}).get('selected_fields'):
            return run_job(directory/'job.json',stage='prepare',live=self.config.get('workflow_mode')=='excel_it')
        if task['data']['synthetic']:
            from report_agent.requirements.demo import SyntheticModel
            from decimal import Decimal
            import sqlite3
            import sqlglot
            from sqlglot import exp
            def fetch(sql, limit):
                with sqlite3.connect(':memory:') as db:
                    db.execute('CREATE TABLE Orders(Code TEXT,Org TEXT,Amount TEXT)')
                    db.executemany('INSERT INTO Orders VALUES(?,?,?)', [('DEMO-001','DEMO','10000.00'),('DEMO-002','DEMO','2500.50')])
                    db.execute('PRAGMA query_only=ON')
                    tree = sqlglot.parse_one(sql, read='tsql')
                    for table in tree.find_all(exp.Table):
                        table.set('db', None); table.set('catalog', None)
                    cursor = db.execute(tree.sql(dialect='sqlite'))
                    names = [d[0] for d in cursor.description]
                    rows = [dict(zip(names, row)) for row in cursor.fetchmany(limit)]
                    for row in rows:
                        if 'amount' in row: row['amount'] = Decimal(row['amount'])
                    return rows
            return run_job(directory/'job.json', stage=stage, client=SyntheticModel(), fetch=fetch)
        return run_job(directory/'job.json', stage=stage, live=True)

    def _generate_confirmed_subset(self,task,job,candidate,selection):
        from .selection_preview import preview_confirmed_subset
        from .diagnostics import execution_diagnostic,retrieval_diagnostic
        from report_agent.requirements.workflow import _render_state
        directory,root=self._paths(task)
        requirement=read(directory/'requirement.json')
        decision_version=None
        try:
            from .report_conflicts import apply_conflict_decisions
            from .registered_report_preview import (
                execute_registered_report_preview, registered_preview_covers,
            )
            recipe,book,conflicts,choices,version=self._report_conflict_context(task,candidate,selection,requirement,job)
            managed_fields={conflict['field_id'] for conflict in conflicts}
            decision_version=version if conflicts else None
            conflict_arguments={'decisions':apply_conflict_decisions(conflicts,choices),'managed_fields':managed_fields}
            job={**job,'effective_saved_source_lookups':book}
            recovery=None
            if recipe:
                bound_job={**job,'registered_report_preview':recipe}
                try:
                    recovery=execute_registered_report_preview(bound_job,requirement,selection,root,lookup_book=book,**conflict_arguments)
                except Exception as exc:
                    if not book:
                        raise
                    _write(root/'registered-saved-lookup-diagnostic.json',{'error_type':type(exc).__name__})
                    recovery=execute_registered_report_preview(bound_job,requirement,selection,root,**conflict_arguments)
                    book=None
            if recovery is None:
                recovery=preview_confirmed_subset(directory,root,requirement,candidate,selection,job)
            elif not managed_fields and not registered_preview_covers(recipe,requirement,selection['consensus'],lookup_book=book):
                # A registered recipe is a shortcut. A new saved physical source
                # gets the normal planner, with no change to the saved choices.
                # Use one coherent sample rather than merging differently grained
                # rows from two independent plans.
                def coverage(result):
                    snapshot=result['snapshot'] or {}
                    if not snapshot.get('rows'):
                        return 0
                    available={col['name'] for col in snapshot['columns']}-set(snapshot.get('unretrieved_columns',[]))
                    return len(available & set(selection['consensus']))

                try:
                    alternative=preview_confirmed_subset(directory,root,requirement,candidate,selection,job)
                    if coverage(alternative)>coverage(recovery):
                        recovery=alternative
                except Exception as exc:
                    _write(root/'subset-alternative-error.json',{'error_type':type(exc).__name__})
            diagnostic=retrieval_diagnostic(recovery['code'])
            if recovery.get('reason'):diagnostic['message']=recovery['reason']+'。'+diagnostic['message']
        except Exception as exc:
            _write(root/'subset-retrieval-error.json',{'error_type':type(exc).__name__})
            diagnostic=execution_diagnostic(exc)
            recovery={'snapshot':None}
        warnings=[*recovery.get('field_issues',[]),diagnostic]
        presentation=dict(job.get('presentation') or {},title=task['data']['title'],
            report_id=requirement['report_id'],revision_id=requirement['revision_id'],scope=requirement['scope'],
            columns=[{'name':f['id'],'label':f['label']} for f in requirement['fields']])
        with _lock(root/'workflow.lock'):
            latest=self._candidate(task)
            if (latest['sha256']!=candidate['sha256'] or
                    selection_summary(latest,self._confirmation(task,latest))['sha256']!=selection['sha256']):
                return {'state':'awaiting_confirmation'}
            if decision_version is not None and decision_version!=self.store.report_conflict_state(
                    task['id'],candidate['sha256'],selection['sha256'])[1]:
                return {'state':'awaiting_confirmation'}
            result=_render_state(root,presentation,recovery['snapshot'],warnings,'html_ready',root/'candidate.json')
            result.update(warning_delivery=True,retrieval_diagnostic=diagnostic)
            _write(root/'status.json',result)
        return result

    def _run_field_refinement(self,task,job):
        from .field_refinement import find_alternatives
        directory,root=self._paths(task)
        rejection=read(root/'field-rejections'/(job['binding']+'.json'))
        candidate=self._candidate(task)
        selected=selection_summary(candidate,self._confirmation(task,candidate))
        current=selected['roles']['it'].get(rejection['field_id'])
        if not current or current['sha256']!=rejection['answer_sha256']:
            return {'state':'awaiting_confirmation'}
        config=read(directory/'job.json')
        preview=None
        if selected['consensus'] and not selected['complete']:
            preview=self._generate_confirmed_subset(task,config,candidate,selected)
        find_alternatives(root,read(directory/'requirement.json'),candidate,config,rejection)
        return preview or {'state':'awaiting_confirmation'}

    def process_next(self):
        job = self.store.claim()
        if job is None:
            deferred=next((self.root/'deferred-refinements').glob('*.json'),None)
            if deferred:
                request=read(deferred)
                try:self.store.enqueue(request['task_id'],'alternatives',request['answer_sha256'],self.config.get('queue_limit',8))
                except ValueError:return False
                deferred.unlink()
                job=self.store.claim()
        if job is None:
            return False
        task = self.store.get(job['task_id'])
        try:
            if job['action']=='alternatives':
                result=self._run_field_refinement(task,job)
            else:
                result = self.runner(task, job['action'] if job['action'] in {'prepare','preview'} else 'all')
            if result['state'] == 'html_ready' and not result.get('warning_delivery'):
                directory, _ = self._paths(task)
                candidate = self._candidate(task)
                columns = candidate.get('query_contract', {}).get('columns', [])
                text = next((c['name'] for c in columns if c['type'] in {'text','date','datetime'}), None)
                number = next((c['name'] for c in columns if c['type'] in {'integer','decimal'}), None)
                if text and number:
                    config = read(directory/'job.json')
                    config['presentation']['charts'] = [{'kind':'bar','dimension':text,'metric':number}]
                    _write(directory/'job.json', config)
                    result = run_job(directory/'job.json', stage='render')
            self.store.finish(job, result['state'],outcome=result)
        except Exception as exc:
            directory, _ = self._paths(task)
            (directory/('private-error-'+job['id']+'.txt')).write_text(traceback.format_exc(), encoding='utf8')
            if job['action']=='generate' and self.config.get('workflow_mode')=='excel_it':
                candidate=self._candidate(task)
                if candidate and selection_summary(candidate,self._confirmation(task,candidate))['complete']:
                    from report_agent.requirements.workflow import _render_state
                    from .diagnostics import retrieval_diagnostic
                    directory,root=self._paths(task);requirement=read(directory/'requirement.json')
                    presentation=dict(read(directory/'job.json').get('presentation') or {},
                        title=requirement['title'],report_id=requirement['report_id'],revision_id=requirement['revision_id'],scope=requirement['scope'],
                        columns=[{'name':f['id'],'label':f['label']} for f in requirement['fields']])
                    diagnostic=retrieval_diagnostic('generation_interrupted')
                    result=_render_state(root,presentation,None,[diagnostic],
                        'html_ready',root/'candidate.json')
                    result.update(warning_delivery=True,generation_error_type=type(exc).__name__,retrieval_diagnostic=diagnostic)
                    _write(root/'status.json',result)
                    self.store.finish(job,'html_ready',outcome=result);return True
            self.store.finish(job, 'failed', '操作未完成，原记录保留。类型：'+type(exc).__name__)
        return True

    def report_file(self, task_id, name):
        if name != Path(name).name or not name or len(name) > 100:
            raise ValueError('非法文件路径')
        task = self.store.get(task_id)
        _, root = self._paths(task)
        status = read(root/'status.json')
        bundle = Path(status['html']).parent.resolve()
        if not bundle.is_relative_to(root.resolve()):
            raise ValueError('报表目录越界')
        from report_agent.presentation.html_report import validate_report_bundle
        manifest = validate_report_bundle(bundle)
        if name != 'manifest.json' and name not in manifest['artifacts']:
            raise KeyError('未登记的报表文件')
        data = (bundle/name).read_bytes()
        if len(data) > 16*1024*1024:
            raise ValueError('报表文件超过预算')
        mime = {'.html':'text/html; charset=utf-8','.css':'text/css; charset=utf-8','.js':'text/javascript; charset=utf-8',
                '.json':'application/json; charset=utf-8','.csv':'text/csv; charset=utf-8'}[Path(name).suffix]
        return data, mime
