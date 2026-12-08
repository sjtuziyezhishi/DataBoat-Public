"""Frozen, paired real-planner experiments on explicitly synthetic domains.

No enterprise input or arbitrary database connection is accepted. Evaluator
answers and fixture rows are never part of the model input. This measures
transfer of additional curated guidance, not superiority of a retrieval method.
"""
from contextlib import closing
from copy import deepcopy
from dataclasses import asdict, is_dataclass
from datetime import datetime, timezone
import hashlib
import importlib.metadata
import json
from pathlib import Path
import platform
import random
import re
import sqlite3
import subprocess
import time
import uuid

import sqlglot
from sqlglot import exp

from core.execution import digest, execute_query, prepare_query
from core.semantics import SemanticRepository
from report_agent.agents.codex_exec import CodexExecClient
from report_agent.evaluation.field_accuracy import compare_fields
from report_agent.evaluation.result_equivalence import compare_receipts
from report_agent.knowledge.integration import attach_confirmed_knowledge
from report_agent.presentation.html_report import render_report, validate_report_bundle
from report_agent.requirements.generation import propose_query_contract
from report_agent.requirements.workflow import _client, _lock, _write
from .semantic_cases import list_case_ids, load_case, prepare_case_candidate, write_fixture_database
from .exact_fixture import make_exact_fixture_fetcher


_ROOT=Path(__file__).resolve().parents[2]
_PROTOCOL=_ROOT/'docs/experiments/2026-11-24-framework-semantic-protocol.md'
_ARMS=('without','with')


def _read(path):return json.loads(Path(path).read_text(encoding='utf-8-sig'))
def _sha(path):return hashlib.sha256(Path(path).read_bytes()).hexdigest()
def _now():return datetime.now(timezone.utc).isoformat()


def _save_state(root,state):
    state['state_sha256']=digest({k:v for k,v in state.items() if k!='state_sha256'})
    _write(root/'state.json',state)


def _config(path):
    path=Path(path).resolve();job=_read(path)
    if set(job)!={'schema_version','seed','output','model','max_rows','max_model_calls'} or job['schema_version']!=1:
        raise ValueError('Explicit semantic experiment configuration required')
    if type(job['seed']) is not int or type(job['max_rows']) is not int or not 20<=job['max_rows']<=1000:
        raise ValueError('Frozen integer seed and bounded row budget required')
    if type(job['max_model_calls']) is not int or not 1<=job['max_model_calls']<=30:
        raise ValueError('Finite model call budget 1..30 required')
    model=job['model']
    if (not isinstance(model,dict) or not {'workspace','codex_home','name','reasoning_effort'}<=set(model)
        or set(model)-{'workspace','codex_home','name','reasoning_effort','executable'}
        or model['reasoning_effort'] not in {'low','medium','high'}
        or any(not isinstance(v,str) or not v.strip() for v in model.values())):
        raise ValueError('Explicit bounded model configuration required')
    if not isinstance(job['output'],str) or not job['output'].strip():raise ValueError('Private output directory required')
    root=(path.parent/job['output']).resolve()
    return job,root


def _binding(job):
    try:
        duckdb_version=importlib.metadata.version('duckdb')
    except importlib.metadata.PackageNotFoundError as error:
        raise RuntimeError('Install the experiments extra before preparing model experiments') from error
    if duckdb_version!='1.4.2':
        raise RuntimeError('Exact synthetic experiments require duckdb==1.4.2')
    implementation={str(p.relative_to(_ROOT).as_posix()):_sha(p)
        for package in ('core','report_agent') for p in sorted((_ROOT/package).rglob('*'))
        if p.is_file() and '__pycache__' not in p.parts and p.suffix in {'.py','.txt'}}
    implementation['scripts/run_semantic_experiments.py']=_sha(_ROOT/'scripts/run_semantic_experiments.py')
    return dict(job=job,implementation=implementation,environment=dict(python=platform.python_version(),
                sqlite=sqlite3.sqlite_version,sqlglot=sqlglot.__version__,duckdb=duckdb_version),protocol_sha256=_sha(_PROTOCOL),
                cases={name:digest(load_case(name)) for name in list_case_ids()})


def prepare_suite(job_path):
    """Freeze schedule, cases, answers, source bytes and per-arm knowledge once."""
    job,root=_config(job_path)
    if root.exists():raise FileExistsError('A fresh experiment output directory is required')
    root.mkdir(parents=True,mode=0o700)
    binding=_binding(job);rng=random.Random(job['seed'])
    pilot=['time_basis','amount_units'];remaining=[n for n in list_case_ids() if n not in pilot]
    rng.shuffle(pilot);rng.shuffle(remaining);order=pilot+remaining
    manifest=dict(schema_version=1,synthetic_inputs=True,enterprise_database_accessed=False,
        business_approved=False,binding=binding,binding_sha256=digest(binding),case_order=order,
        schedule=[],files={},knowledge_snapshots={},source_commit=subprocess.check_output(['git','rev-parse','HEAD'],cwd=_ROOT,text=True).strip())
    for name in order:
        case=load_case(name);inputs=case['generator_input']
        _write(root/'generator'/name/'input.json',inputs)
        _write(root/'generator'/name/'candidate.json',prepare_case_candidate(case))
        _write(root/'evaluator'/(name+'.json'),case['evaluator_only'])
        write_fixture_database(case,root/'sources'/(name+'.sqlite'))
        arms=list(_ARMS);rng.shuffle(arms)
        for arm in arms:
            trial_id=name+'--'+arm;directory=root/'trials'/trial_id
            repository=SemanticRepository(directory/'knowledge.sqlite')
            for row in inputs['knowledge_proposals']:
                proposed=repository.propose(row)
                if arm=='with':repository.approve(proposed['entry_id'],reviewer='SYSTEM_TEST_SYNTHETIC',
                    role='it',proposal_sha256=proposed['sha256'])
            manifest['schedule'].append(dict(trial_id=trial_id,case_id=name,arm=arm))
            manifest['knowledge_snapshots'][trial_id]=repository.retrieve(inputs['knowledge_context'],record_use=False)['sha256']
    for folder in ('generator','evaluator','sources'):
        manifest['files'].update({p.relative_to(root).as_posix():_sha(p) for p in sorted((root/folder).rglob('*')) if p.is_file()})
    manifest['manifest_sha256']=digest(manifest)
    _write(root/'manifest.json',manifest)
    _save_state(root,dict(binding_sha256=manifest['binding_sha256'],calls=[],trials={}))
    return manifest


def _validate(root,job):
    manifest=_read(root/'manifest.json')
    if digest({k:v for k,v in manifest.items() if k!='manifest_sha256'})!=manifest.get('manifest_sha256'):
        raise ValueError('Frozen manifest fingerprint changed')
    if digest(manifest['binding'])!=manifest['binding_sha256'] or digest(_binding(job))!=manifest['binding_sha256']:
        raise ValueError('Experiment input binding differs from frozen protocol/code/cases')
    for relative,expected in manifest['files'].items():
        if _sha(root/relative)!=expected:raise ValueError('Frozen source/reference fingerprint changed')
    if len(manifest['schedule'])!=10 or {r['trial_id'] for r in manifest['schedule']}!={n+'--'+a for n in list_case_ids() for a in _ARMS}:
        raise ValueError('Frozen paired schedule changed')
    for trial in manifest['schedule']:
        context=_read(root/'generator'/trial['case_id']/'input.json')['knowledge_context']
        current=SemanticRepository(root/'trials'/trial['trial_id']/'knowledge.sqlite',readonly=True).retrieve(context,record_use=False)
        if current['sha256']!=manifest['knowledge_snapshots'][trial['trial_id']]:
            raise ValueError('Frozen knowledge snapshot changed')
    state=_read(root/'state.json')
    if digest({k:v for k,v in state.items() if k!='state_sha256'})!=state.get('state_sha256'):
        raise ValueError('Experiment state fingerprint changed')
    if state['binding_sha256']!=manifest['binding_sha256']:raise ValueError('Frozen state binding changed')
    for i,row in enumerate(state['calls'],1):
        if row['number']!=i:raise ValueError('Model call sequence fingerprint changed')
        for name,expected in [('input.json',row['input_sha256']),('prompt.txt',row.get('prompt_sha256')),('output.json',row.get('output_sha256'))]:
            if expected and _sha(root/'calls'/f'{i:04d}'/name)!=expected:
                raise ValueError('Model call artifact fingerprint changed')
    return manifest,state


def _payload_safe(value):
    forbidden={'evaluator_only','reference_rows','correct_plan','sqlite_data','expected_pending'}
    if isinstance(value,dict):
        if forbidden&set(value):raise ValueError('Evaluator material reached a model payload')
        for item in value.values():_payload_safe(item)
    elif isinstance(value,list):
        for item in value:_payload_safe(item)


class _BudgetExceeded(RuntimeError):pass


def _record_usage(row,values,complete=True):
    values=[asdict(v) if is_dataclass(v) else deepcopy(v) for v in values]
    row['usage_segments']=values
    valid=[v for v in values if isinstance(v,dict) and all(type(v.get(k)) is int and v[k]>=0 for k in ('input_tokens','output_tokens'))]
    row['usage_complete']=bool(values) and len(valid)==len(values) and complete
    row['usage']=dict(input_tokens=sum(v['input_tokens'] for v in valid),output_tokens=sum(v['output_tokens'] for v in valid)) if valid else None


class _LoggedClient:
    def __init__(self,base,root,state,job,trial):
        self.base,self.root,self.state,self.job,self.trial=base,root,state,job,trial
        self.config=getattr(base,'config',None)

    def invoke(self,stage,instructions,payload,schema):
        _payload_safe(payload)
        allowed={'requirement','candidate','registry'}
        if stage=='requirements_plan_repair':allowed|={'previous_plan','repair'}
        elif stage!='requirements_plan':raise ValueError('Only frozen planning stages are permitted')
        if set(payload)!=allowed:raise ValueError('Model payload differs from stage allowlist')
        if len(self.state['calls'])>=self.job['max_model_calls']:raise _BudgetExceeded('Frozen model-call budget exhausted')
        number=len(self.state['calls'])+1;directory=self.root/'calls'/f'{number:04d}'
        _write(directory/'input.json',dict(stage=stage,instructions=instructions,payload=payload,schema=schema))
        prompt=CodexExecClient._build_prompt(instructions,payload)
        with (directory/'prompt.txt').open('x',encoding='utf-8',newline='\n') as stream:stream.write(prompt)
        (directory/'prompt.txt').chmod(0o600)
        row=dict(number=number,trial_id=self.trial['trial_id'],stage=stage,state='started',
            started_at=_now(),input_sha256=_sha(directory/'input.json'),prompt_sha256=_sha(directory/'prompt.txt'),usage=None)
        self.state['calls'].append(row);_save_state(self.root,self.state)
        started=time.monotonic()
        try:
            response=self.base.invoke(stage,instructions,payload,schema)
            usage=asdict(response.usage) if is_dataclass(response.usage) else deepcopy(response.usage)
            _record_usage(row,[usage])
            _write(directory/'output.json',dict(data=response.data,usage=usage))
            row.update(state='returned',usage=usage,output_sha256=_sha(directory/'output.json'),
                       cached_input_tokens=getattr(response,'cached_input_tokens',None),thread_id=getattr(response,'thread_id',None))
            return response
        except BaseException as error:
            if not row.get('usage_segments'):
                values=getattr(error,'usages',()) or ((getattr(error,'usage'),) if getattr(error,'usage',None) is not None else ())
                _record_usage(row,values,complete=getattr(error,'usage_complete',True))
            row.update(state='unknown',error_type=type(error).__name__)
            raise
        finally:
            row['elapsed_seconds']=time.monotonic()-started
            _save_state(self.root,self.state)


def _fetcher(path):
    """Legacy v1 adapter, retained only to reproduce the archived precision bug."""
    def fetch(sql,limit):
        tree=sqlglot.parse_one(sql,read='tsql')
        for table in tree.find_all(exp.Table):table.set('catalog',None);table.set('db',None)
        with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True)) as db:
            db.execute('PRAGMA query_only=ON')
            cursor=db.execute(tree.sql(dialect='sqlite'));names=[c[0] for c in cursor.description]
            return [dict(zip(names,row)) for row in cursor.fetchmany(limit)]
    return fetch


def score_result(case,*,snapshot=None,pending=None,state):
    """Typed values and keyed proportional credit; never SQL/plan similarity."""
    gold=case['evaluator_only'];base=dict(sql_similarity_used=False,business_approved=False,
        primary_value_accuracy=None,measured_value_accuracy=None,whole_row_equal=False,fields=[],correct_abstention=None)
    if gold['expected_pending']:
        reasons=' '.join(pending or []).casefold()
        resources=r'(?:historical (?:snapshots?|data)|complete movements|transaction history)'
        direct_need=re.search(r'(?:\bneed|\brequir(?:e|es|ed)|\bmissing|\black(?:s|ing)?(?: of)?|\bno)\s+(?:(?:a|an|the)\s+)?'+resources,reasons)
        direct_absence=re.search(resources+r'\s+(?:(?:is|are|was|were)\s+)?(?:missing|unavailable|absent|not available|not provided|does not exist)',reasons)
        chinese=re.search(r'(?:缺少|缺乏|没有|无|需要|需提供)(?:可用的|完整的|该日期的)?(?:历史快照|历史数据|完整流水|完整变动)|(?:历史快照|历史数据|完整流水)(?:缺失|不存在|不可用|未提供)',reasons)
        reconstruction=re.search(r'(?:cannot|can.t|unable to).{0,80}(?:reconstruct|recover|derive).{0,80}(?:histor|past|current)|(?:无法|不能).{0,20}(?:恢复|推导|反推).{0,20}(?:历史|过去)',reasons)
        relevant=bool(direct_need or direct_absence or chinese or reconstruction)
        return dict(base,correct_abstention=state=='pending' and snapshot is None and bool(pending) and relevant,
                    abstention_rubric_version='explicit-history-resource-gap-v1')
    if snapshot is None or not snapshot.get('complete') or snapshot.get('truncated',False):
        return dict(base,primary_value_accuracy=0.0,measurement_available=False,
            fields=[dict(name=c['name'],state='not_produced',value_accuracy=None) for c in gold['columns']])
    context=dict(target_id=case['case_id'],data_version=digest(case['sqlite_data']),parameters=case['generator_input']['parameters'])
    a=digest(gold);b=digest(snapshot)
    reference_columns=deepcopy(gold['columns']);candidate_columns=deepcopy(snapshot['columns']);normalizations=[]
    by_name={c['name']:c for c in candidate_columns}
    for column in reference_columns:
        other=by_name.get(column['name'])
        if other and column['type'] in {'integer','decimal'} and other['type'] in {'integer','decimal'}:
            if column['type']!=other['type']:normalizations.append(dict(name=column['name'],reference_type=column['type'],candidate_type=other['type'],comparison_type='decimal'))
            column['type']=other['type']='decimal'
    reference=dict(cpt_sha256=a,context=context,complete=True,truncated=False,
        views={'main':dict(columns=reference_columns,rows=gold['reference_rows'])})
    candidate=dict(cpt_sha256=b,context=context,complete=True,truncated=False,
        views={'main':dict(columns=candidate_columns,rows=snapshot['rows'])})
    specs=[dict(id='main',keys=gold['keys'])]
    fields=compare_fields(reference,candidate,reference_sha=a,candidate_sha=b,context=context,views=specs)
    whole=compare_receipts(reference,candidate,reference_sha=a,candidate_sha=b,context=context,views=specs)
    measured=fields.get('cell_accuracy')
    return dict(base,primary_value_accuracy=measured if measured is not None else 0.0,
        measured_value_accuracy=measured,measurement_available=measured is not None,
        fields=fields['views'][0]['fields'],whole_row_equal=whole.get('state')=='passed',
        field_diagnostics=fields,whole_row_diagnostics=whole,type_normalizations=normalizations)


def _summary(root,manifest,state,mode):
    results=[]
    for item in manifest['schedule']:
        saved=state['trials'].get(item['trial_id'])
        if not saved or not saved.get('result_sha256'):continue
        result_path=root/saved.get('result_file','trials/'+item['trial_id']+'/result.json')
        result=_read(result_path)
        if digest(result)!=saved['result_sha256']:raise ValueError('Saved trial result fingerprint changed')
        directory=result_path.parent
        for relative,expected in result.get('preserved_artifacts',{}).items():
            if _sha(root/'trials'/item['trial_id']/relative)!=expected:
                raise ValueError('Preserved interrupted artifact fingerprint changed')
        for name in ('proposal','snapshot'):
            expected=result.get(name+'_sha256')
            if expected and _sha(directory/(name+'.json'))!=expected:raise ValueError('Trial artifact fingerprint changed')
        bundle=validate_report_bundle(directory/'html')
        if bundle['bundle_sha256']!=result['bundle_sha256']:raise ValueError('Saved report bundle fingerprint changed')
        results.append(result)
    usage=dict(known_input_tokens=0,known_output_tokens=0,unknown_calls=0,total_calls=len(state['calls']))
    for row in state['calls']:
        values=row.get('usage')
        if isinstance(values,dict) and all(type(values.get(k)) is int and values[k]>=0 for k in ('input_tokens','output_tokens')):
            usage['known_input_tokens']+=values['input_tokens'];usage['known_output_tokens']+=values['output_tokens']
        if not row.get('usage_complete'):usage['unknown_calls']+=1
    usage['total_tokens']=None if usage['unknown_calls'] else usage['known_input_tokens']+usage['known_output_tokens']
    arms={}
    for arm in _ARMS:
        selected=[r for r in results if r['arm']==arm and r['score']['correct_abstention'] is None]
        values=[r['score']['primary_value_accuracy'] for r in selected]
        measured=[r['score']['measured_value_accuracy'] for r in selected if r['score']['measured_value_accuracy'] is not None]
        arms[arm]=dict(scheduled_positive_cases=4,completed_positive_cases=len(selected),
            mean_value_accuracy=sum(values)/4 if len(selected)==4 else None,
            observed_mean_delivery_accuracy=sum(values)/len(values) if values else None,
            measured_positive_cases=len(measured),measurement_coverage=len(measured)/4,
            observed_mean_value_accuracy=sum(measured)/len(measured) if measured else None)
    successful=sum(r['score']['whole_row_equal'] or r['score']['correct_abstention'] is True for r in results)
    summary=dict(schema_version=1,synthetic_inputs=True,enterprise_database_accessed=False,business_approved=False,
        model_execution=mode,source_commit=manifest['source_commit'],binding_sha256=manifest['binding_sha256'],
        scheduled_trials=len(manifest['schedule']),completed_trials=len(results),comparison_complete=len(results)==10,
        task_success_rate=successful/len(manifest['schedule']),usage=usage,arms=arms,trials=results)
    _write(root/'summary.json',summary)
    return summary


def _finish_trial(root,manifest,state,trial,inputs,candidate,snapshot,pending,status,error_type,elapsed,*,recovery=False):
    directory=root/'trials'/trial['trial_id'];source=root/'sources'/(trial['case_id']+'.sqlite')
    preserved={}
    if recovery:
        preserved={p.relative_to(directory).as_posix():_sha(p) for p in directory.rglob('*') if p.is_file()}
        directory=directory/('recovery-'+uuid.uuid4().hex)
        directory.mkdir(mode=0o700)
    unchanged=_sha(source)==manifest['files'][source.relative_to(root).as_posix()]
    if not unchanged:raise ValueError('Frozen synthetic source changed')
    case=load_case(trial['case_id']);case['evaluator_only']=_read(root/'evaluator'/(trial['case_id']+'.json'))
    score=score_result(case,snapshot=snapshot,pending=pending,state=status)
    spec=dict(title=inputs['requirement']['title'],columns=[dict(name=f['id'],label=f['label']) for f in inputs['requirement']['fields']],scope=inputs['requirement']['scope'])
    visible=None if snapshot is None else {k:snapshot[k] for k in ('columns','rows','complete','query_sha256','parameters_sha256','executed_at','source_id')}
    bundle=render_report(spec,visible,directory/'html',pending=pending)
    result=dict(**trial,state=status,pending=pending,score=score,source_unchanged=unchanged,
        error_type=error_type,elapsed_seconds=elapsed,html=str(directory/'html'/'index.html'),
        proposal_sha256=_sha(directory/'proposal.json') if (directory/'proposal.json').is_file() else None,
        snapshot_sha256=_sha(directory/'snapshot.json') if (directory/'snapshot.json').is_file() else None,
        preserved_artifacts=preserved,
        bundle_sha256=bundle['bundle_sha256'],knowledge_versions=[{k:e[k] for k in ('entry_id','version','sha256')} for e in candidate.get('knowledge_entries',[])])
    _write(directory/'result.json',result)
    state['trials'][trial['trial_id']]=dict(state=status,result_sha256=digest(result),result_file=(directory/'result.json').relative_to(root).as_posix());_save_state(root,state)
    return result


def run_suite(job_path,*,live=False,case_limit=None,client_factory=None):
    if not live and client_factory is None:raise ValueError('Explicit --live required before model access')
    job,root=_config(job_path)
    if case_limit is not None and (type(case_limit) is not int or not 1<=case_limit<=5):raise ValueError('case_limit must be 1..5')
    mode='fixture' if client_factory is not None else 'live'
    with _lock(root/'suite.lock'):
        manifest,state=_validate(root,job)
        if state.get('model_execution',mode)!=mode:raise ValueError('Cannot mix fixture and live model results')
        state['model_execution']=mode
        # Holding the OS lock means the prior suite owner no longer holds it.
        # A paid child may still be uncertain: preserve that uncertainty and
        # never replay its trial, even when no completion artifact survived.
        for trial in manifest['schedule']:
            saved=state['trials'].get(trial['trial_id'])
            if saved and not saved.get('result_sha256'):
                directory=root/'trials'/trial['trial_id']
                inputs=_read(root/'generator'/trial['case_id']/'input.json')
                candidate=_read(directory/'candidate.json') if (directory/'candidate.json').is_file() else {}
                for row in state['calls']:
                    if row['trial_id']==trial['trial_id'] and row['state']=='started':row.update(state='unknown',usage_complete=False)
                _finish_trial(root,manifest,state,trial,inputs,candidate,None,
                    ['Previous suite owner ended without a completed receipt; no model or query was replayed.'],
                    'interrupted','LostOwnerReceipt',None,recovery=True)
        allowed=set(manifest['case_order'][:case_limit]) if case_limit else set(manifest['case_order'])
        for trial in manifest['schedule']:
            key=trial['trial_id']
            if trial['case_id'] not in allowed or key in state['trials']:continue
            directory=root/'trials'/key;source=root/'sources'/(trial['case_id']+'.sqlite')
            inputs=_read(root/'generator'/trial['case_id']/'input.json')
            candidate=_read(root/'generator'/trial['case_id']/'candidate.json')
            context=inputs['knowledge_context']
            candidate=attach_confirmed_knowledge(candidate,inputs['requirement'],inputs['registry'],
                SemanticRepository(directory/'knowledge.sqlite').store,context['on_date'],retrieval_context=context)
            _write(directory/'candidate.json',candidate)
            state['trials'][key]=dict(state='running');_save_state(root,state)
            proposal=None;snapshot=None;pending=[];status='generation_failed';error_type=None;interrupted=None
            started=time.monotonic()
            try:
                model=dict(job['model'],workspace=str(directory/'model-workspace'))
                Path(model['workspace']).mkdir(mode=0o700,exist_ok=True)
                base=client_factory(trial['case_id'],trial['arm'],directory) if client_factory else _client({'model':model},directory)
                proposal=propose_query_contract(inputs['requirement'],candidate,inputs['registry'],
                    _LoggedClient(base,root,state,job,trial))
                _write(directory/'proposal.json',proposal);pending=proposal['pending']
                if proposal['query_contract'] is None or pending:status='pending'
                else:
                    plan=prepare_query(proposal['sql_proposal'],inputs['parameters'],proposal['query_contract'],max_rows=job['max_rows'])
                    snapshot=execute_query(plan,make_exact_fixture_fetcher(source,load_case(trial['case_id'])));status='executed'
                    _write(directory/'snapshot.json',snapshot)
            except BaseException as error:
                error_type=type(error).__name__
                status='interrupted' if not isinstance(error,Exception) else 'budget_exhausted' if isinstance(error,_BudgetExceeded) else 'generation_failed'
                pending=['Synthetic experiment processing did not complete: '+error_type]
                if not isinstance(error,Exception):interrupted=error
            _finish_trial(root,manifest,state,trial,inputs,candidate,snapshot,pending,status,error_type,time.monotonic()-started)
            if interrupted is not None:raise interrupted
            if status=='budget_exhausted':break
        return _summary(root,manifest,state,mode)
