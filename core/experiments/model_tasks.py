"""Synthetic E3 inputs and formal real-model execution, without model fixtures.

The sole injected dependency is an actual read-only local SQLite driver. The
production entry CLI has no SQLite option; this experiment uses Framework.run.
No enterprise connection, evaluator answer or credential enters a model input.
"""
from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess

import sqlglot
from sqlglot import exp

from core.execution import digest, RegisteredNamespaceCatalog, validate_registered_read_only_sql
from core.framework import Framework
from core.semantics import SemanticRepository
from report_agent.evidence.index import EvidenceRecord, NormalizedEvidenceIndex
from report_agent.requirements.confirmation import ConfirmationStore
from report_agent.requirements.workflow import _lock, _write
from report_agent.presentation.html_report import validate_report_bundle


_ROOT=Path(__file__).resolve().parents[2]
_ORIGIN='SYSTEM_TEST_SYNTHETIC'
_SOURCE='synthetic-e3-orders'
_CODE=('core/experiments/model_tasks.py','scripts/prepare_three_entry_model_experiment.py',
       'scripts/run_three_entry_model_experiment.py')


def _read(path):
    return json.loads(Path(path).read_text(encoding='utf-8-sig'))


def _sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _versions(rows):
    return [{key:row[key] for key in ('entry_id','version','sha256')} for row in rows]


def _implementation():
    suffixes={'.py','.txt','.md','.json','.yaml','.yml'}
    paths={p for package in ('core','report_agent','apps') for p in (_ROOT/package).rglob('*')
           if p.is_file() and '__pycache__' not in p.parts and p.suffix in suffixes}
    paths.update(_ROOT/name for name in _CODE if (_ROOT/name).is_file())
    return {p.relative_to(_ROOT).as_posix():_sha(p) for p in sorted(paths)}


def prepare_three_entry_model_experiment(output, *, model, codex_home, workspace):
    """Create fresh private synthetic inputs only; never construct a model client."""
    root=Path(output).resolve(); workspace=Path(workspace).resolve(); auth=Path(codex_home).resolve()
    if root.exists():
        raise FileExistsError('A fresh experiment output directory is required')
    if not isinstance(model,str) or not model.strip() or any(ord(c)<32 for c in model):
        raise ValueError('Explicit model name required')
    if not workspace.is_dir() or any(workspace.iterdir()):
        raise ValueError('An existing empty model workspace is required')
    if (root.is_relative_to(workspace) or workspace.is_relative_to(root)
            or root.is_relative_to(auth) or auth.is_relative_to(root)):
        raise ValueError('Fixture, model workspace and authentication paths must be separate')
    root.mkdir(parents=True,mode=0o700)
    resources=[dict(database='demo',schema='dbo',table='Orders',source_sha256=digest({'origin':_ORIGIN,'table':'Orders'}),
        provenance=_ORIGIN+' local SQLite source',columns=[
            dict(name='Code',type='nvarchar'),dict(name='Org',type='nvarchar'),dict(name='Amount',type='decimal(18,2)')])]
    schema=digest({'resources':resources})
    context=dict(terms=['order code'],source_id=_SOURCE,organization='DEMO',schema_sha256=schema,
                 on_date=datetime.now(timezone.utc).date().isoformat(),scope=['field:order_number'])
    runtime=dict(source_id=_SOURCE,database='demo',resources=resources,schema_sha256=schema,
        profile_id=_ORIGIN+'_NO_ENTERPRISE_PROFILE',profiles_file=_ORIGIN+'_UNUSED.json',expected_address='192.0.2.24',
        qa_scope=dict(subjects=[_ORIGIN+':e3-user'],company_scope='DEMO',department_id='synthetic-pilot',
                      scope_bindings={'company_scope':'org'},knowledge_scope=context['scope']))
    _write(root/'runtime.json',runtime)
    database=root/'source.sqlite'
    with closing(sqlite3.connect(database)) as db, db:
        db.execute('CREATE TABLE Orders(Code TEXT PRIMARY KEY NOT NULL, Org TEXT NOT NULL, Amount TEXT NOT NULL)')
        db.executemany('INSERT INTO Orders VALUES(?,?,?)',[
            ('DEMO-001','DEMO','10000.00'),('DEMO-002','DEMO','2500.50'),('OTHER-001','OTHER','999.00')])
    database.chmod(0o600)
    repository=SemanticRepository(root/'knowledge.sqlite')
    proposed=repository.propose(dict(entry_id='synthetic-e3-order-code',term='order code',kind='term',
        source_id=_SOURCE,organization='DEMO',schema_sha256=schema,valid_from='2000-01-01',valid_until='2099-12-31',
        scope=context['scope'],raw_feedback_refs=[_ORIGIN+':prior-feedback:1'],
        content={'rule':'Order codes are text identifiers: preserve the complete identifier including hyphens.'}))
    approved=repository.approve(proposed['entry_id'],reviewer=_ORIGIN,role='it',proposal_sha256=proposed['sha256'])
    _write(root/'knowledge-request.json',{**context,'database':str(root/'knowledge.sqlite')})
    _write(root/'platform.json',dict(schema_version=1,knowledge_db='knowledge.sqlite',output='framework-runs'))
    table='schema:u9:table:dbo.Orders'; source_hash=resources[0]['source_sha256']
    records=[EvidenceRecord(table,'u9','Orders','synthetic order code amount organization','',('order','code','amount'),(),source_hash)]
    for column in resources[0]['columns']:
        terms={'Code':('order code','order_number','number','订单号'),
               'Amount':('amount','金额'),'Org':('organization','组织')}[column['name']]
        records.append(EvidenceRecord('schema:u9:column:dbo.Orders.'+column['name'],'u9',column['name'],
            column['type']+' '+column['name'],table,terms,(),source_hash))
    index=NormalizedEvidenceIndex(1,tuple(records),{'u9':source_hash},{'selected_catalog_tables':['dbo.Orders']})
    index.save(root/'index.json')
    requirement=dict(schema_version=1,report_id='synthetic-e3-html',revision_id='r1',title=_ORIGIN+' real-model orders',
        grain='one row per order, no grouping or aggregation',fields=[
            dict(id='order_number',label='订单号',meaning='order code'),
            dict(id='amount',label='金额',meaning='Orders.Amount, exact decimal amount')],
        scope={'organization':{'state':'confirmed','value':'DEMO'}},parameters=[dict(name='org',type='text',default='DEMO')],
        metrics=[],guidance=[_ORIGIN+': curated synthetic source facts: Orders.Code identifies exactly one order; '
            'Orders.Amount is the stored exact decimal amount, and Orders.Org is the owning organization. '
            'Preserve one row per order without aggregation. Use Orders.Org = @org for the organization filter; '
            'return all matching orders, no business TOP.'])
    _write(root/'requirement.json',requirement)
    model_config=dict(name=model,reasoning_effort='low',codex_home=str(auth),workspace=str(workspace))
    applications={}

    def application(name,jobs):
        folder=root/name; folder.mkdir(mode=0o700)
        paths=[]; tasks=[]
        for number,job in enumerate(jobs,1):
            label='' if len(jobs)==1 else '-'+str(number)
            job_path=folder/('job'+label+'.json'); task_path=folder/('task'+label+'.json')
            _write(job_path,job)
            _write(task_path,dict(application=name,job=job_path.name,knowledge_context=context))
            paths.append(str(job_path));tasks.append(str(task_path))
        applications[name]=dict(jobs=paths,tasks=tasks)

    raw=(b'<WorkBook><TableDataMap><TableData name="detail" class="com.fr.data.impl.DBTableData">'
         b'<Connection class="com.fr.data.impl.NameDatabaseConnection"><DatabaseName>U8_SYNTHETIC</DatabaseName>'
         b'</Connection><Query>SELECT TOP 20 code AS order_number, amount AS amount FROM dbo.old_items '
         b"WHERE Org = 'DEMO'</Query></TableData></TableDataMap><Report name=\"SYSTEM_TEST_SYNTHETIC\"/></WorkBook>")
    (root/'source.cpt').write_bytes(raw)
    (root/'migration-requirements.txt').write_text(_ORIGIN+': migrate the original order_number/amount interface to dbo.Orders.Code/Amount, '
        "with Orders.Org = 'DEMO', preserve full text codes and exact decimal amounts. Source is a synthetic local fixture; no enterprise approval.",encoding='utf8')
    application('report_migration',[dict(report_id='synthetic-e3-migration',source_cpt=str(root/'source.cpt'),source_sha256=_sha(root/'source.cpt'),
        evidence_index=str(root/'index.json'),output=str(root/'report_migration/runs'),target_connection=_ORIGIN+'_READONLY',
        codex_home=str(auth),architecture='monolithic_c',preparation='planner_direct',model=model,reasoning='low',
        max_rows=20,retrieval_budget=20,table_budget=20,max_schema_records=5000,retry_budget=1,timeout_seconds=600,
        requirements_file=str(root/'migration-requirements.txt'),semantic_knowledge_file=str(root/'knowledge-request.json'))])
    application('html_reports',[dict(requirement=str(root/'requirement.json'),index=str(root/'index.json'),runtime=str(root/'runtime.json'),
        confirmation_db=str(root/'html_reports/confirmations.sqlite'),output=str(root/'html_reports/runs'),
        parameters={'org':'DEMO'},scope_bindings={'org':'organization'},max_rows=20,knowledge_db=str(root/'knowledge.sqlite'),
        knowledge_context=context,model=model_config,presentation=dict(title=requirement['title'],columns=[
            dict(name='order_number',label='订单号'),dict(name='amount',label='金额',decimals=2)],charts=[]))])
    application('data_qa',[dict(question=question,request_id='synthetic-e3-request-'+str(number),session_id='synthetic-e3-session',
        subject=_ORIGIN+':e3-user',department_id='synthetic-pilot',company_scope='DEMO',runtime=str(root/'runtime.json'),
        query_contract=str(root/'data_qa/html-contract.json'),parameters={'org':'DEMO'},max_rows=20,
        knowledge_request=str(root/'knowledge-request.json'),output=str(root/'data_qa/runs'),model=model_config)
        for number,question in enumerate((
            _ORIGIN+': List all DEMO order codes and their amounts using the frozen contract.',
            _ORIGIN+': Independently retrieve the full order-number and amount detail for DEMO using the same frozen contract; do not use conversation history.'),1)])
    implementation=_implementation()
    manifest=dict(schema_version=1,root=str(root),manifest=str(root/'manifest.json'),origin=_ORIGIN,
        platform=str(root/'platform.json'),runtime=str(root/'runtime.json'),source_database=str(database),source_sha256=_sha(database),
        workspace=str(workspace),codex_home=str(auth),knowledge_context=context,shared_entry=_versions([approved])[0],
        applications=applications,execution_adapter='registered_readonly_local_sqlite_callback',default_model_factory=True,
        paid_model_called=False,enterprise_database_accessed=False,business_approved=False,implementation=implementation,
        source_commit=subprocess.check_output(['git','rev-parse','HEAD'],cwd=_ROOT,text=True).strip(),
        deferred_inputs={'data_qa/html-contract.json':'Bound only to the actual formal HTML planning output after prepare.'},
        commands=[['python','scripts/run_three_entry_model_experiment.py','--manifest',str(root/'manifest.json'),'--live']],
        input_files={str(p.relative_to(root).as_posix()):_sha(p) for p in sorted(root.rglob('*'))
            if p.is_file() and p.name not in {'knowledge.sqlite'}})
    manifest['sha256']=digest(manifest)
    _write(root/'manifest.json',manifest)
    return manifest


def _manifest(path):
    manifest=_read(path)
    if manifest.get('sha256')!=digest({k:v for k,v in manifest.items() if k!='sha256'}):
        raise ValueError('Manifest fingerprint changed')
    root=Path(manifest['root']).resolve()
    if Path(path).resolve()!=root/'manifest.json':
        raise ValueError('Manifest location changed')
    for relative,fingerprint in manifest['input_files'].items():
        target=(root/relative).resolve()
        if not target.is_relative_to(root) or _sha(target)!=fingerprint:
            raise ValueError('Fixture input fingerprint changed')
    if _implementation()!=manifest['implementation']:
        raise ValueError('Experiment implementation fingerprint changed')
    workspace=Path(manifest['workspace'])
    if not workspace.is_dir():
        raise ValueError('Model workspace no longer exists')
    found=SemanticRepository(root/'knowledge.sqlite').retrieve(manifest['knowledge_context'],record_use=False)['entries']
    if _versions(found)!=[manifest['shared_entry']]:
        raise ValueError('Frozen shared knowledge version changed')
    return manifest


def make_fixture_fetcher(manifest_path):
    """Read actual synthetic SQLite rows after the shared registered SQL gate."""
    manifest=_manifest(manifest_path); source=Path(manifest['source_database']); runtime=_read(manifest['runtime'])
    catalog=RegisteredNamespaceCatalog(runtime['resources'])
    receipt_path=Path(manifest['root'])/'readonly-fetches.json'
    receipts=_read(receipt_path) if receipt_path.exists() else []

    def fetch(sql,limit):
        if type(limit) is not int or not 1<=limit<=21:
            raise ValueError('Bounded synthetic fetch required')
        if _sha(source)!=manifest['source_sha256']:
            raise ValueError('Synthetic source fingerprint changed')
        validate_registered_read_only_sql(sql,limit,catalog,default_database=runtime['database'])
        tree=sqlglot.parse_one(sql,read='tsql')
        for table in tree.find_all(exp.Table):
            table.set('db',None);table.set('catalog',None)
        with closing(sqlite3.connect(source.as_uri()+'?mode=ro',uri=True)) as db:
            db.execute('PRAGMA query_only=ON')
            cursor=db.execute(tree.sql(dialect='sqlite'))
            columns=[item[0] for item in cursor.description]
            rows=[dict(zip(columns,row)) for row in cursor.fetchmany(limit)]
        after=_sha(source)
        receipts.append(dict(query_sha256=digest(sql),limit=limit,row_count=len(rows),mode='ro',query_only=True,
            source_sha256_before=manifest['source_sha256'],source_sha256_after=after,
            database_modified=after!=manifest['source_sha256'],origin=_ORIGIN))
        _write(receipt_path,receipts)
        if receipts[-1]['database_modified']:
            raise ValueError('Synthetic source changed during read')
        return rows

    fetch.receipts=receipts
    return fetch


def _audits(root):
    records=[]; invalid=[]
    for path in sorted(root.glob('**/invocations/*.json')):
        row=_read(path)
        if row.get('version')!=1 or row.get('status') not in {'succeeded','failed'} or not row.get('prompt_sha256'):
            invalid.append(str(path));continue
        records.append(dict(path=str(path),sha256=_sha(path),**row))
    known=[r['usage'] for r in records if isinstance(r.get('usage'),dict) and
           all(type(r['usage'].get(key)) is int and r['usage'][key]>=0 for key in ('input_tokens','output_tokens'))]
    return dict(recorded_model_invocations=len(records),stages=dict(Counter(r['stage'] for r in records)),
        successful=sum(r['status']=='succeeded' for r in records),failed=sum(r['status']=='failed' for r in records),
        known_input_tokens=sum(r.get('input_tokens',0) for r in known),known_output_tokens=sum(r.get('output_tokens',0) for r in known),
        usage_complete=bool(records) and len(known)==len(records) and not invalid,invalid_receipts=invalid,records=records)


def _stage(root,state,name,operation):
    prior=state['stages'].get(name)
    if prior:
        if prior['state']=='started':
            raise ValueError('Interrupted stage is uncertain and will not be replayed: '+name)
        return prior['result']
    state['stages'][name]={'state':'started'};_write(root/'execution-state.json',state)
    try:
        result=operation()
    except Exception as exc:
        result={'state':'framework_exception','error_type':type(exc).__name__}
    state['stages'][name]={'state':'finished','result':result}
    _write(root/'execution-state.json',state)
    return result


def _fixture_rows(snapshot):
    if not snapshot or not snapshot.get('complete'):
        return False
    columns=[c['name'] for c in snapshot['columns']]
    if set(columns)!={'order_number','amount'}:
        return False
    try:
        rows=[dict(zip(columns,row)) for row in snapshot['rows']]
        values=sorted((r['order_number'],Decimal(str(r['amount']))) for r in rows)
        return values==[('DEMO-001',Decimal('10000.00')),('DEMO-002',Decimal('2500.50'))]
    except (ValueError,TypeError,ArithmeticError):
        return False


def _check_qa_idempotency(root, operation, expected):
    before=digest(_audits(root)['records'])
    repeated=operation()
    after=digest(_audits(root)['records'])
    return dict(result=repeated,same_result=digest(repeated)==digest(expected),
                model_audit_before=before,model_audit_after=after,zero_new_model_invocations=before==after)


def _audit_files(root):
    return {path.relative_to(root).as_posix():_sha(path) for path in sorted(root.glob('**/invocations/*.json'))}


def _output_evidence(root,result):
    """Pin declared application files, complete HTML assets and raw audit inventory."""
    files={}; bundles={}

    def add(path):
        path=Path(path).resolve()
        if not path.is_relative_to(root):
            raise ValueError('Declared experiment artifact escapes the private root')
        if path.is_file():
            files[path.relative_to(root).as_posix()]=_sha(path)

    def walk(value):
        if isinstance(value,dict):
            for child in value.values():walk(child)
        elif isinstance(value,list):
            for child in value:walk(child)
        elif isinstance(value,str):
            path=Path(value)
            if path.is_absolute() and path.resolve().is_relative_to(root) and path.is_file():
                add(path)

    walk(result['applications']);walk(result['model_audit']['records'])
    html=result['applications']['html_reports']
    if html.get('html'):
        directory=Path(html['html']).parent.resolve()
        if not directory.is_relative_to(root):
            raise ValueError('HTML bundle escapes the private root')
        bundles[directory.relative_to(root).as_posix()]=validate_report_bundle(directory)['bundle_sha256']
        for path in directory.rglob('*'):
            if path.is_file():add(path)
        candidate=html.get('candidate')
        latest=Path(candidate).parent/'latest-result.json' if candidate else None
        if latest and latest.is_file():
            add(latest)
            receipt=_read(latest)
            name=receipt['path']
            if Path(name).name!=name:
                raise ValueError('Snapshot artifact path must remain inside its revision')
            add(latest.parent/name)
    for path in (root/'data_qa/html-contract.json',root/'data_qa/runs/qa.sqlite',root/'html_reports/confirmations.sqlite',
                 root/'readonly-fetches.json',root/'execution-state.json'):
        if path.is_file():add(path)
    return dict(files=files,bundles=bundles,audit_files=_audit_files(root))


def _check_completed(root,saved):
    evidence=saved.get('output_evidence')
    if not isinstance(evidence,dict):
        raise ValueError('Completed artifact evidence is missing')
    for relative,expected in evidence['files'].items():
        path=(root/relative).resolve()
        if not path.is_relative_to(root) or not path.is_file() or _sha(path)!=expected:
            raise ValueError('Completed experiment artifact fingerprint changed')
    if _audit_files(root)!=evidence['audit_files'] or digest(_audits(root))!=digest(saved['model_audit']):
        raise ValueError('Completed model audit inventory or records changed')
    for relative,expected in evidence['bundles'].items():
        directory=(root/relative).resolve()
        if (not directory.is_relative_to(root)
                or validate_report_bundle(directory)['bundle_sha256']!=expected):
            raise ValueError('Completed HTML bundle fingerprint changed')


def run_three_entry_model_experiment(manifest_path, *, live=False):
    """Use real default clients/factory; only --live may enter formal model calls."""
    manifest=_manifest(manifest_path); root=Path(manifest['root'])
    if not live:
        return dict(state='prepared',manifest=str(manifest_path),paid_model_called=False,
                    enterprise_database_accessed=False,business_approved=False)
    with _lock(root/'controller.lock'):
        result_path=root/'result.json'
        if result_path.exists():
            saved=_read(result_path)
            if (saved.get('manifest_sha256')!=manifest['sha256']
                    or saved.get('sha256')!=digest({k:v for k,v in saved.items() if k!='sha256'})):
                raise ValueError('Completed experiment result fingerprint changed')
            _check_completed(root,saved)
            return saved
        if any(Path(manifest['workspace']).iterdir()):
            raise ValueError('New model calls require an empty workspace; inspect prior partial work before recovery')
        state_path=root/'execution-state.json'
        state=_read(state_path) if state_path.exists() else {'manifest_sha256':manifest['sha256'],'stages':{}}
        if state.get('manifest_sha256')!=manifest['sha256']:
            raise ValueError('Execution input binding changed')
        framework=Framework(manifest['platform']); apps=manifest['applications']
        fetch=make_fixture_fetcher(manifest_path)
        migration=_stage(root,state,'migration',lambda:framework.run(apps['report_migration']['tasks'][0],live=True))
        html_prepare=_stage(root,state,'html_prepare',lambda:framework.run(apps['html_reports']['tasks'][0],stage='prepare',live=True))
        html_job=_read(apps['html_reports']['jobs'][0]); requirement=_read(root/'requirement.json')
        html_root=Path(html_job['output'])/requirement['report_id']/requirement['revision_id']
        candidate_path=Path(html_prepare.get('candidate',''))
        candidate=_read(candidate_path) if candidate_path.is_file() else None
        ready=bool(candidate and candidate.get('query_contract') and not candidate.get('planning_pending')
            and not any(m.get('code')!='semantic_confirmation_pending' for m in candidate.get('missing',[])))
        if ready:
            def confirm():
                store=ConfirmationStore(html_job['confirmation_db']);answers=[]
                for role in ('finance','it'):
                    question=next(q for q in candidate['questions'] if q['scope']=='report' and q['role']==role)
                    answers.append(store.append_answer(candidate['report_id'],candidate['revision_id'],candidate['requirement_sha256'],
                        candidate['sha256'],question['question_id'],question['revision'],role,_ORIGIN+'_'+role,
                        'accepted',_ORIGIN+' simulated fixture-plan confirmation only; no company approval.',
                        ['report'],'synthetic-e3-plan-'+role))
                return {'state':'synthetic_plan_confirmation','answers':answers,'business_approved':False}
            _stage(root,state,'html_confirmation',confirm)
            html=_stage(root,state,'html_generate',lambda:framework.run(apps['html_reports']['tasks'][0],stage='generate',live=True,fetch=fetch))
            contract_path=root/'data_qa/html-contract.json';contract=candidate['query_contract']
            if contract_path.exists() and _read(contract_path)!=contract:
                raise ValueError('QA frozen HTML contract changed')
            if not contract_path.exists():_write(contract_path,contract)
            first=_stage(root,state,'qa_first',lambda:framework.run(apps['data_qa']['tasks'][0],live=True,fetch=fetch))
            second=_stage(root,state,'qa_second',lambda:framework.run(apps['data_qa']['tasks'][1],live=True,fetch=fetch))
            observation=_stage(root,state,'qa_idempotency',lambda:_check_qa_idempotency(root,
                lambda:framework.run(apps['data_qa']['tasks'][1],live=True,fetch=fetch),second))
            idempotent=observation.get('same_result') is True and observation.get('zero_new_model_invocations') is True
        else:
            html=html_prepare;idempotent=False
            first,second=[dict(state='dependency_unavailable',request_id=_read(path)['request_id'],
                dependency='html_plan',pending=['HTML planning did not produce a resolved frozen contract; this QA request was not executed.'],
                model_invoked=False,query_executed=False,business_approved=False) for path in apps['data_qa']['jobs']]
        _write(root/'readonly-fetches.json',fetch.receipts)
        audits=_audits(root)
        html_data=Path(html.get('html','')).parent/'data.json' if html.get('html') else None
        snapshot=_read(html_data) if html_data and html_data.is_file() else None
        candidate_file=Path(migration.get('candidate_file',''))
        migration_ok=(migration.get('state')=='candidate_generated' and migration.get('candidate_generated') is True
            and migration.get('sql_dataset_count',0)>0 and not migration.get('missing_dataset_ids')
            and candidate_file.is_file() and _sha(candidate_file)==migration.get('candidate_sha256')
            and migration.get('candidate_sha256')!=migration.get('source_sha256')
            and any(r['stage']=='monolithic' and r['status']=='succeeded' for r in audits['records']))
        bundle=validate_report_bundle(html_data.parent) if html_data and html_data.is_file() else {}
        html_ok=(html.get('state')=='html_ready' and html.get('delivery_scope')=='full' and not html.get('pending')
            and bundle.get('bundle_sha256')==html.get('bundle_sha256')
            and _fixture_rows(snapshot) and audits['stages'].get('requirements_plan',0)>0
            and audits['stages'].get('requirements_sql',0)>0)
        qa_ok=(all(r.get('state')=='answered' and _fixture_rows(r.get('snapshot')) for r in (first,second))
               and audits['stages'].get('qa_sql',0)>=2)
        knowledge_paths=[root/'report_migration/runs/inputs/semantic-knowledge.json',html_root/'semantic-knowledge.json']
        knowledge_matches=all(p.is_file() and _versions(_read(p)['entries'])==[manifest['shared_entry']] for p in knowledge_paths)
        knowledge_matches=knowledge_matches and all((r.get('knowledge_usage') or {}).get('entries')==[manifest['shared_entry']] for r in (first,second))
        source_unchanged=_sha(Path(manifest['source_database']))==manifest['source_sha256']
        success=bool(migration_ok and html_ok and qa_ok and idempotent and knowledge_matches and source_unchanged and audits['usage_complete'])
        result=dict(state='complete' if success else 'finished_with_pending',origin=_ORIGIN,
            manifest_sha256=manifest['sha256'],paid_model_called=audits['recorded_model_invocations']>0,
            enterprise_database_accessed=False,business_approved=False,
            strict_success=dict(migration=migration_ok,html=html_ok,qa=qa_ok,idempotency=idempotent,
                                shared_knowledge=knowledge_matches,source_unchanged=source_unchanged),
            applications=dict(report_migration=migration,html_reports=html,data_qa=dict(first=first,second=second)),
            model_audit=audits,source_sha256_before=manifest['source_sha256'],source_sha256_after=_sha(Path(manifest['source_database'])),
            execution_adapter=manifest['execution_adapter'],limits='Synthetic fixture execution, not enterprise acceptance or historical conversational reasoning.')
        result['output_evidence']=_output_evidence(root,result)
        result['sha256']=digest(result)
        _write(result_path,result)
        return result
