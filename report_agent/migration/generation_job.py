"""File-driven single-report generation through the single-model C core."""
from dataclasses import asdict,replace
from contextlib import ExitStack
from copy import deepcopy
import hashlib,json,re,tempfile,uuid
import xml.etree.ElementTree as ET
from pathlib import Path,PurePosixPath

from report_agent.agents.codex_exec import CodexExecClient,CodexExecConfig
from report_agent.agents.base import GenerationError,RetryableGenerationError
from report_agent.domain.artifacts import ModelUsage
from report_agent.agents.codex_stage import json_safe
from report_agent.evidence.index import NormalizedEvidenceIndex, EvidenceIndexFingerprintMismatch
from report_agent.evidence.retriever import EnterpriseEvidenceRetriever
from report_agent.evidence.schema_scope import model_record_catalog
from report_agent.evidence.preparation import DataPreparationMode,EvidencePreparationService,build_codex_data_expert
from report_agent.ingestion.cpt_dependencies import audit_cpt_dependencies
from report_agent.migration.cpt_case import load_private_cpt_case
from report_agent.migration.checkpoint import CheckpointStore
from report_agent.migration.source_scope import source_scope_contract
from report_agent.orchestration.codex_factory import CodexAgentContext
from report_agent.orchestration.single_model import SingleModelFactory as CodexVariantFactory,require_single_model
from report_agent.orchestration.variants import ArchitectureVariant,VariantContext
from report_agent.reporting.finereport_parameters import compile_finereport_query
from report_agent.reporting.original_migration import build_original_migration
from report_agent.reporting.partial_delivery import deliver_partial_report,recover_safe_rejected_sql
from report_agent.reporting.scoped_queries import execution_query_scopes
from report_agent.ingestion.finereport_xml import parse_finereport_xml
from report_agent.review.feedback_workset import load_guides
from report_agent.review.site import _slug


def _read(path):return json.loads(Path(path).read_text(encoding='utf-8-sig'))
def _write(path,value):
    Path(path).write_text(json.dumps(json_safe(value),ensure_ascii=False,indent=2),encoding='utf8')
def _sha(raw):return hashlib.sha256(raw).hexdigest()


def _source_contracts(records,raw,*,allow_partial=False):
    if not isinstance(records,list):raise ValueError('Source output contracts must be a list')
    expected={node.get('name'):''.join(node.find('Query').itertext()) for node in parse_finereport_xml(raw).findall('./TableDataMap/TableData') if node.find('Query') is not None}
    result={}
    for record in records:
        name=record.get('dataset_name');columns=record.get('columns')
        if record.get('requirements_only') is True:
            if (name in result or name not in expected or record.get('verified') is not False or columns not in (None,[]) or
                    record.get('source_cpt_sha256')!=_sha(raw) or record.get('source_sql_sha256')!=_sha(expected[name].encode())):
                raise ValueError('Template requirements must bind exact CPT/query without claiming source schema')
            from report_agent.reporting.template_output_scope import validate_template_output_scope
            selection=validate_template_output_scope(raw,name,record.get('template_output_scope'))
            result[name]={'columns':[],'verified':False,'requirements_only':True,
                'source_cpt_sha256':record['source_cpt_sha256'],'source_sql_sha256':record['source_sql_sha256'],
                'template_output_scope':selection,'scope':'Original template requirements only; full source query interface not verified'}
            continue
        if (name in result or name not in expected or record.get('verified') is not True or
            record.get('source_cpt_sha256')!=_sha(raw) or record.get('source_sql_sha256')!=_sha(expected[name].encode()) or
            not isinstance(columns,list) or not columns or any(not isinstance(c,str) or not c for c in columns) or len(set(columns))!=len(columns)):
            raise ValueError('Source output contract is not bound to the exact CPT/query')
        result[name]={key:record[key] for key in ['columns','verified','source_cpt_sha256','source_sql_sha256']}
        result[name]['scope']='independently measured output field names; not business equivalence'
        if 'template_output_scope' in record:
            from report_agent.reporting.template_output_scope import validate_template_output_scope
            result[name]['template_output_scope']=validate_template_output_scope(raw,name,record['template_output_scope'],columns)
    if not allow_partial and set(result)!=set(expected):raise ValueError('Source output contracts do not cover all SQL datasets')
    return result


def _metadata_snapshot(filename, limit=64*1024*1024):
    # Bound metadata even when it cannot be decoded; do not let unavailable
    # evidence consume unbounded memory before a safe CPT can be delivered.
    with Path(filename).open('rb') as stream:
        data = stream.read(limit + 1)
    if len(data) > limit: raise ValueError('Generation metadata exceeds byte budget')
    return data


def _load_generation_source_contracts(filename, raw):
    """Unknown metadata stays pending; explicit source/query conflicts reject."""
    if filename is None: return {}, [], None
    try:
        data = _metadata_snapshot(filename)
    except (OSError, ValueError):
        return {}, [{'kind': 'source_contract_unavailable_or_incomplete', 'reason_code': 'unavailable_or_over_budget'}], None
    fingerprint = _sha(data)
    try:
        records = json.loads(data.decode('utf-8-sig'))
    except (ValueError, UnicodeError, RecursionError):
        return {}, [{'kind': 'source_contract_unavailable_or_incomplete', 'reason_code': 'invalid_metadata'}], fingerprint
    expected = {node.get('name'): _sha(''.join(node.find('Query').itertext()).encode())
                for node in parse_finereport_xml(raw).findall('./TableDataMap/TableData')
                if node.find('Query') is not None}
    tasks = []; valid = []
    if not isinstance(records, list):
        records = []
        tasks.append({'kind': 'source_contract_unavailable_or_incomplete', 'reason_code': 'invalid_metadata'})
    counts = {}
    for record in records:
        if not isinstance(record, dict): continue
        name = record.get('dataset_name')
        if isinstance(name, str): counts[name] = counts.get(name, 0) + 1
        if ('source_cpt_sha256' in record and record['source_cpt_sha256'] != _sha(raw)) or (
                isinstance(name, str) and name in expected and 'source_sql_sha256' in record and
                record['source_sql_sha256'] != expected[name]):
            raise ValueError('Source output contract fingerprint mismatch')
    for record in records:
        name = record.get('dataset_name') if isinstance(record, dict) else None
        if not isinstance(name, str) or name not in expected or counts.get(name) != 1:
            tasks.append({'kind': 'source_contract_unavailable_or_incomplete', 'reason_code': 'ambiguous_or_unknown_record'})
            continue
        try:
            _source_contracts([record], raw, allow_partial=True)
            valid.append(record)
        except (ValueError, TypeError, KeyError, AttributeError):
            tasks.append({'kind': 'source_contract_unavailable_or_incomplete', 'reason_code': 'unverified_or_invalid_record',
                          'dataset_name': name})
    contracts = _source_contracts(valid, raw, allow_partial=True)
    missing = sorted(set(expected) - set(contracts), key=lambda value: str(value))
    if missing:
        tasks.append({'kind': 'source_contract_unavailable_or_incomplete', 'reason_code': 'partial_coverage',
                      'dataset_names': missing})
    return contracts, tasks, fingerprint


def _load_generation_evidence(filename):
    try:
        data = _metadata_snapshot(filename)
    except (OSError, ValueError):
        data = None
    fingerprint = _sha(data) if data is not None else None
    try:
        value = json.loads(data.decode('utf-8-sig')) if data is not None else None
        return NormalizedEvidenceIndex.from_dict(value), [], fingerprint
    except EvidenceIndexFingerprintMismatch:
        raise
    except (ValueError, TypeError, KeyError, AttributeError, UnicodeError, RecursionError):
        index = NormalizedEvidenceIndex(1, (), {'u9': 'unavailable'}, {'origin': 'unavailable'})
        return index, [{'kind': 'evidence_index_unavailable', 'reason_code': 'unavailable_or_invalid_metadata'}], fingerprint


def _load_feedback_inventory(filename, expected_sha):
    """Optional preparation metadata cannot suppress valid-template delivery.

    A readable pinned file with a conflicting hash remains a hard error. The
    observed bytes/absence are frozen separately from the declared fingerprint.
    """
    try:
        data = _metadata_snapshot(filename)
    except (OSError, ValueError):
        return None, 'unavailable_or_over_budget', None
    actual_sha = _sha(data)
    if actual_sha != expected_sha:
        raise ValueError('Feedback inventory fingerprint mismatch')
    try:
        snapshot = json.loads(data.decode('utf-8-sig'))
        snapshot = snapshot.get('rows') if isinstance(snapshot, dict) else snapshot
        # This constructor validates the same frozen name inventory used by the
        # actual feedback service, without creating directories or opening IO.
        from report_agent.evidence.preparation_feedback import EvidenceFeedbackService
        EvidenceFeedbackService(None, snapshot, None, Path('.'))
    except (ValueError, TypeError, KeyError, AttributeError, UnicodeError, RecursionError):
        return None, 'unverified_or_invalid_metadata', actual_sha
    return snapshot, None, actual_sha


def _load_feedback_transport_metadata(filename):
    """Read optional metadata; syntax/availability gaps are not source failures.

    Explicit unsafe origins/connection names and inline credentials remain hard
    configuration conflicts. No connector, login or credential file is opened.
    """
    try:data=_metadata_snapshot(filename)
    except (OSError,ValueError):return None,'unavailable_or_over_budget',None
    fingerprint=_sha(data)
    try:value=json.loads(data.decode('utf-8-sig'))
    except (ValueError,UnicodeError,RecursionError):return None,'unverified_or_invalid_metadata',fingerprint
    inline={'password','pwd','user','username','token','access_token','refresh_token','api_key','client_secret','authorization','connection_string','credentials','credential','database_credentials','admin_credentials'}
    if isinstance(value,dict) and {key.casefold() for key in value}&inline:
        raise ValueError('Inline feedback transport credentials are forbidden')
    if isinstance(value,dict) and value.get('kind')=='registered_composite_catalog_v1':
        from report_agent.connectors.composite_catalog import CompositeCatalogTransport
        CompositeCatalogTransport(value)
        value['profiles_file']=str((Path(filename).parent/value['profiles_file']).resolve())
        return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode(),None,fingerprint
    if isinstance(value,dict):
        from report_agent.connectors.finereport_readonly import FineReportReadonlyTransport
        # Explicit unsafe fields remain conflicts even when unrelated optional
        # metadata is absent. Constructor validation performs no IO or login.
        if isinstance(value.get('base_url'),str) and value['base_url']:
            FineReportReadonlyTransport({'base_url':value['base_url'],'connection_name':'UNCONFIGURED'})
        if isinstance(value.get('connection_name'),str) and value['connection_name']:
            FineReportReadonlyTransport({'base_url':'http://127.0.0.1','connection_name':value['connection_name']})
    required={'base_url','connection_name','database','credentials_file'}
    if not isinstance(value,dict) or not required<=set(value) or any(not isinstance(value[k],str) or not value[k] or '\0' in value[k] for k in required):
        return None,'unverified_or_invalid_metadata',fingerprint
    from report_agent.connectors.finereport_readonly import FineReportReadonlyTransport
    FineReportReadonlyTransport(dict(value)) # Constructor-only deterministic safety checks.
    value['credentials_file']=str((Path(filename).parent/value['credentials_file']).resolve())
    runtime=json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()
    return runtime,None,fingerprint


def _assert_feedback_transport_unchanged(filename,expected_sha):
    try:matches=_sha(_metadata_snapshot(filename))==expected_sha
    except (OSError,ValueError):matches=False
    if not matches:raise ValueError('Feedback transport configuration changed')


def _load_declared_source_guidance(job,job_path):
    """Snapshot declared instructions; unavailable accepted inputs suppress models.

    Parsed identity/path/fingerprint/confirmation conflicts remain hard errors.
    Feedback's existing validated loader consumes copied exact ledger/source
    bytes, preserving relative paths without rereading mutable instructions.
    """
    requirements='';guides=[];pins={};tasks=[]
    for field in ['requirements_file','human_guides_file','feedback_resolution_file']:
        if not job.get(field):continue
        filename=(job_path.parent/job[field]).resolve();reason=None;data=None;dependencies={}
        try:data=_metadata_snapshot(filename)
        except (OSError,ValueError):reason='unavailable_or_over_budget'
        fingerprint=_sha(data) if data is not None else None
        value=None
        if data is not None:
            try:value=data.decode('utf-8-sig') if field=='requirements_file' else json.loads(data.decode('utf-8-sig'))
            except (UnicodeError,ValueError,RecursionError):reason='unverified_or_invalid_metadata'
        loaded=[]
        if not reason and field=='requirements_file':requirements=value
        elif not reason and field=='human_guides_file':
            if not isinstance(value,list) or any(not isinstance(row,dict) for row in value):raise ValueError('Human guides must be a list of objects')
            if any(row.get('report_id')!=job['report_id'] for row in value):raise ValueError('Human guidance report mismatch')
            loaded=value
        elif not reason:
            if (not isinstance(value,dict) or value.get('report_id')!=job['report_id'] or not isinstance(value.get('entries'),list)
                or any(not isinstance(entry,dict) for entry in value['entries'])):raise ValueError('Feedback resolution identity or entry contract mismatch')
            for key in ['parent_sha256','candidate_sha256']:
                if key in value and (not isinstance(value[key],str) or not re.fullmatch('[a-f0-9]{64}',value[key])):raise ValueError('Feedback resolution lineage fingerprint contract mismatch')
            snapshots={}
            for entry in value['entries']:
                if 'instruction_confirmed' in entry and type(entry['instruction_confirmed']) is not bool:raise ValueError('Feedback instruction confirmation contract mismatch')
                if not isinstance(entry.get('feedback_ref'),str) or not entry['feedback_ref']:raise ValueError('Feedback source identity contract mismatch')
                if 'status' in entry and not isinstance(entry['status'],str):raise ValueError('Feedback status contract mismatch')
                if entry.get('instruction_confirmed') is True and entry.get('status') in ('applied','engineering_pending') and not str(entry.get('instruction','')).strip():raise ValueError('Confirmed guidance requires an instruction')
                ref=entry.get('source');name=ref.get('path') if isinstance(ref,dict) else None
                if not isinstance(name,str) or not name or '\\' in name or ':' in name or PurePosixPath(name).is_absolute() or '..' in PurePosixPath(name).parts:
                    raise ValueError('Invalid feedback source path')
                source=(filename.parent/name).resolve()
                if not source.is_relative_to(filename.parent):raise ValueError('Invalid feedback source path')
                declared=ref.get('sha256')
                if not isinstance(declared,str) or not re.fullmatch('[a-f0-9]{64}',declared):raise ValueError('Feedback source fingerprint contract mismatch')
                try:raw=_metadata_snapshot(source)
                except (OSError,ValueError):
                    dependencies[name]={'declared_sha256':declared,'observed_sha256':None,'available':False};reason='unavailable_or_over_budget';continue
                actual=_sha(raw);dependencies[name]={'declared_sha256':declared,'observed_sha256':actual,'available':True}
                if actual!=declared:raise ValueError('Feedback source fingerprint changed')
                # An unrelated missing dependency must never mask an observed
                # source identity/hash/test-record conflict in available bytes.
                from report_agent.review.feedback_resolution import validate_source
                with tempfile.TemporaryDirectory(prefix='source-guidance-validation-') as directory:
                    root=Path(directory);target=root/name;target.parent.mkdir(parents=True,exist_ok=True);target.write_bytes(raw);target.chmod(0o600)
                    try:validate_source(root,ref,job['report_id'],entry['feedback_ref'])
                    except (UnicodeError,json.JSONDecodeError):reason='unverified_or_invalid_metadata'
                snapshots[name]=raw
            if not reason:
                with tempfile.TemporaryDirectory(prefix='source-guidance-metadata-') as directory:
                    root=Path(directory);ledger=root/filename.name;ledger.write_bytes(data);ledger.chmod(0o600)
                    for name,raw in snapshots.items():
                        target=root/name
                        if target==ledger:raise ValueError('Feedback source collides with resolution metadata')
                        target.parent.mkdir(parents=True,exist_ok=True);target.write_bytes(raw);target.chmod(0o600)
                    try:loaded=load_guides(ledger)
                    except (OSError,UnicodeError,json.JSONDecodeError):reason='unverified_or_invalid_metadata'
        pins[field]={'observed_sha256':fingerprint,'available':reason is None,'state':reason or 'available','dependency_fingerprints':dependencies}
        if reason:tasks.append({'kind':'source_guidance_unavailable','metadata_field':field,'reason_code':reason,'owner':'framework_manager','requires_company_answer':False})
        else:guides.extend(loaded)
    return requirements,guides,pins,tasks


def _runtime_initialization_history(output,input_hash,source_sha256,report_id):
    """Startup usage is job-level accounting, never a made-up SQL dataset."""
    history=[]
    for number,path in enumerate(sorted((output/'runtime-initialization-attempts').glob('attempt-*.json')),1):
        event=_read(path)
        if (path.name!=f'attempt-{number:03d}.json' or type(event.get('attempt')) is not int or event['attempt']!=number or event.get('input_hash')!=input_hash
            or event.get('source_cpt_sha256')!=source_sha256 or event.get('report_id')!=report_id
            or event.get('scope')!='runtime_constructor_error_protocol_not_model_invocation_certificate' or event.get('framework_model_invoke_reached') is not False):
            raise ValueError('Runtime initialization history input conflict')
        usage=[ModelUsage(**row) for row in event['reported_usages']]
        if (type(event.get('usage_complete')) is not bool or type(event.get('known_tokens')) is not int or event['known_tokens']!=sum(row.total_tokens for row in usage)
            or not isinstance(event.get('unsupported_usage_metadata_types'),list) or any(not isinstance(x,str) for x in event['unsupported_usage_metadata_types'])
            or event['unsupported_usage_metadata_types'] and event['usage_complete']):
            raise ValueError('Runtime initialization usage history conflict')
        history.append(event)
    return history


def _runtime_error_name(error):
    return type.__dict__['__name__'].__get__(type(error),type(type(error)))


def _record_runtime_initialization_failure(output,input_hash,source_sha256,report_id,error,history):
    # Read stored protocol data only. Foreign exception properties/iterators and
    # ModelUsage subclasses must never run inside this availability handler.
    raw=BaseException.__dict__['__dict__'].__get__(error,type(error))
    stored={key:value for key,value in dict.items(raw) if type(key) is str}
    value=stored.get('usages');unsupported=[]
    if value is None:reported=[]
    elif type(value) in (tuple,list):reported=list(value)
    else:reported=[];unsupported.append('unverified_usage_container')
    if not reported and stored.get('usage') is not None:reported.append(stored['usage'])
    typed=[]
    for usage in reported:
        if type(usage) is not ModelUsage:
            unsupported.append('unverified_usage_record');continue
        fields=object.__getattribute__(usage,'__dict__')
        fields={key:value for key,value in dict.items(fields) if type(key) is str}
        expected={'stage':str,'input_tokens':int,'output_tokens':int,'model':str,'version':int}
        if set(fields)!=set(expected) or any(type(fields[key]) is not kind for key,kind in expected.items()):
            unsupported.append('unverified_usage_record');continue
        try:typed.append(ModelUsage(**fields))
        except (ValueError,TypeError):unsupported.append('unverified_usage_record')
    canonical=any(type(error) is kind for kind in (RuntimeError,OSError,ImportError,FileNotFoundError,ModuleNotFoundError,PermissionError,TimeoutError,ConnectionError))
    complete=stored.get('usage_complete',canonical) is True and not unsupported
    event={'attempt':len(history)+1,'input_hash':input_hash,'source_cpt_sha256':source_sha256,'report_id':report_id,'scope':'runtime_constructor_error_protocol_not_model_invocation_certificate',
        'error_type':_runtime_error_name(error),'reported_usages':[asdict(usage) for usage in typed],
        'known_tokens':sum(usage.total_tokens for usage in typed),'usage_complete':complete,
        'unsupported_usage_metadata_types':unsupported,'framework_model_invoke_reached':False}
    directory=output/'runtime-initialization-attempts';directory.mkdir(exist_ok=True)
    target=directory/f'attempt-{event["attempt"]:03d}.json'
    if target.exists():raise ValueError('Runtime initialization attempt already exists')
    with target.open('x',encoding='utf8') as stream:json.dump(event,stream,ensure_ascii=False,indent=2)
    history.append(event)


class _RecordedClient:
    def __init__(self,client,directory,*,semantic_guard=None):
        self.client=client;self.config=client.config;self.directory=directory;self.semantic_guard=semantic_guard
    def invoke(self,stage,instructions,payload,output_schema):
        if self.semantic_guard is not None:
            try:self.semantic_guard()
            except ValueError as error:
                from report_agent.agents.base import DeterministicHardFailure
                raise DeterministicHardFailure('Business definition snapshot changed before client invocation') from error
        call_id=uuid.uuid4().hex
        _write(self.directory/(call_id+'.json'),
               {'stage':stage,'instructions':instructions,'payload':payload,'output_schema':output_schema})
        result=self.client.invoke(stage,instructions,payload,output_schema)
        _write(self.directory/(call_id+'-output.json'),
               {'stage':stage,'data':result.data,'usage':asdict(result.usage),
                'scope':'raw model output; not accepted SQL or business approval'})
        return result


def generate_report(job_path,*,live=False,resume=False,evidence_transport=None,evidence_inventory=None):
    # Keep the output guard alive through every return and exception, including
    # terminal resume and final delivery. Preflight itself acquires no lock.
    with ExitStack() as run_resources:
        return _generate_report(job_path,live=live,resume=resume,
            evidence_transport=evidence_transport,evidence_inventory=evidence_inventory,
            run_resources=run_resources)


def _generate_report(job_path,*,live,resume,evidence_transport,evidence_inventory,run_resources):
    job_path=Path(job_path).resolve();job=_read(job_path)
    if isinstance(job,dict):require_single_model(job.get('architecture'))
    required={'report_id','source_cpt','source_sha256','evidence_index','output','target_connection',
              'codex_home','architecture','preparation','model','reasoning','max_rows','retrieval_budget'}
    allowed=required|{'codex_executable','retry_budget','timeout_seconds','requirements_file',
                      'human_guides_file','feedback_resolution_file','semantic_knowledge_file','static_module_evidence','source_view_scope','generation_dataset_ids','parameter_types','table_budget','max_schema_records','source_contracts_file','source_report_name','query_scope_mode','evidence_feedback','total_token_admission_limit'}
    if not isinstance(job,dict) or set(job)-allowed or not required<=set(job):raise ValueError('Invalid generation job fields')
    if 'total_token_admission_limit' in job and (type(job['total_token_admission_limit']) is not int or job['total_token_admission_limit']<=0):
        raise ValueError('Positive total token admission limit required')
    from report_agent.execution.report_query_scope import check_scope_mode,LEGACY_SCOPE_MODE,REPORT_SCOPE_MODE
    scope_mode=check_scope_mode(job.get('query_scope_mode',LEGACY_SCOPE_MODE))
    _slug(job['report_id']);mode=DataPreparationMode(job['preparation']);architecture=ArchitectureVariant(job['architecture'])
    def path(name):return (job_path.parent/job[name]).resolve()
    raw=path('source_cpt').read_bytes()
    if _sha(raw)!=job['source_sha256']:raise ValueError('Source CPT fingerprint mismatch')
    if not isinstance(job['target_connection'],str) or not job['target_connection'].strip():raise ValueError('Target named connection is required')
    for key in ['max_rows','retrieval_budget']:
        if type(job[key]) is not int or job[key]<=0:raise ValueError('Invalid generation limit: '+key)
    from report_agent.migration.evidence_revision_run import feedback_policy
    policy=feedback_policy(job.get('evidence_feedback'))
    feedback_requested=policy['enabled']
    if 'source_view_scope' in job and feedback_requested:
        raise ValueError('Source view scope pins one index; evidence feedback requires a new scope and job')
    inventory_snapshot=None;feedback_transport_sha=None;feedback_transport_bytes=None;feedback_transport_state='not_configured_or_not_required';inventory_fingerprint=None;feedback_tasks=[]
    if policy['enabled']:
        for key,default,cap in [('table_budget',20,20),('max_schema_records',5000,5000),('retrieval_budget',40,40)]:
            if type(job.get(key,default)) is not int or not 1<=job.get(key,default)<=cap:
                raise ValueError('Finite evidence feedback limit required: '+key)
        inventory_path=(job_path.parent/policy['inventory_file']).resolve()
        inventory_snapshot,unavailable,inventory_fingerprint=_load_feedback_inventory(inventory_path,policy['inventory_sha256'])
        if unavailable:
            feedback_tasks.append({'kind':'feedback_inventory_unavailable','reason_code':unavailable})
            policy={**policy,'enabled':False,'max_revisions':0}
        elif evidence_inventory is not None and evidence_inventory!=inventory_snapshot:
            raise ValueError('Injected feedback inventory differs from frozen file')
    if policy['enabled'] and policy.get('transport_config'):
        feedback_transport_bytes,unavailable,feedback_transport_sha=_load_feedback_transport_metadata((job_path.parent/policy['transport_config']).resolve())
        feedback_transport_state=unavailable or 'available'
        if unavailable:
            feedback_tasks.append({'kind':'feedback_transport_unavailable','reason_code':unavailable})
            policy={**policy,'enabled':False,'max_revisions':0}
    case=load_private_cpt_case(path('source_cpt'),report_id=job['report_id'])
    audit=audit_cpt_dependencies(path('source_cpt'))
    if audit['source_sha256']!=case.source_sha256 or _sha(raw)!=case.source_sha256:raise ValueError('CPT changed during preflight')
    if audit['duplicate_definition_names']:
        raise ValueError('Resolve ambiguous CPT dataset definitions before generation')
    definitions={row['legacy_dataset_id']:row for row in audit['definitions']}
    scopes=execution_query_scopes(raw)
    top_ids={r['source_dataset_id'] for r in scopes if r['top_level']}
    nested_scopes=[r for r in scopes if not r['top_level']]
    datasets=[row for row in case.datasets if row.kind=='sql' and row.dataset_id in top_ids]
    selection_configured = 'generation_dataset_ids' in job
    requested_ids = {dataset.dataset_id for dataset in datasets}
    if selection_configured:
        selection = job['generation_dataset_ids']
        if (not isinstance(selection,list) or not selection
                or any(not isinstance(value,str) or value not in requested_ids for value in selection)
                or len(set(selection)) != len(selection)):
            raise ValueError('generation_dataset_ids must be nonempty unique existing top-level SQL dataset IDs')
        requested_ids = set(selection)
    requested_datasets = [dataset for dataset in datasets if dataset.dataset_id in requested_ids]
    not_requested_datasets = [dataset for dataset in datasets if dataset.dataset_id not in requested_ids]
    static_workbook = not scopes
    contracts, contract_tasks, contract_fingerprint = _load_generation_source_contracts(
        path('source_contracts_file') if job.get('source_contracts_file') else None, raw)
    index, evidence_tasks, evidence_fingerprint = _load_generation_evidence(path('evidence_index'))
    technical_tasks = [{**task, 'owner': 'framework_manager', 'requires_company_answer': False}
                       for task in contract_tasks + evidence_tasks + feedback_tasks]
    technical_tasks.extend({'kind':'generation_dataset_not_requested','dataset_id':dataset.dataset_id,
        'state':'not_requested','owner':'framework_manager','requires_company_answer':False,
        'model_calls':0,'generation_tokens':0,'preparation_tokens':0}
        for dataset in not_requested_datasets)
    view_scope=None;scope_errors={};metadata_requests=[]
    if 'source_view_scope' in job:
        from report_agent.migration.source_view_scope import load_source_view_scope,_decode
        config=job['source_view_scope']
        if (not isinstance(config,dict) or set(config)!={'file','sha256'}
                or not isinstance(config['file'],str) or not config['file']
                or not isinstance(config['sha256'],str) or not re.fullmatch('[a-f0-9]{64}',config['sha256'])):
            raise ValueError('Explicit source view scope file and SHA256 required')
        def unavailable_scope(reason,error=None):
            from report_agent.migration.static_module_input import snapshot_static_module_input
            observed=None
            try:
                with (job_path.parent/config['file']).open('rb') as stream:raw_scope=stream.read(65537)
            except OSError:raw_scope=None
            if raw_scope is not None:
                observed=_sha(raw_scope)
                if len(raw_scope)>65536 or observed!=config['sha256']:raise ValueError('Source view scope fingerprint changed')
                identity=_decode(raw_scope)
                if (not isinstance(identity,dict) or identity.get('report_id')!=job['report_id']
                        or identity.get('source_sha256')!=case.source_sha256):raise ValueError('Source view scope identity mismatch')
            requests=[{'dataset_id':d.dataset_id,'reason_code':reason,'owner':'framework_manager',
                'requires_company_answer':False} for d in requested_datasets]
            return {'fingerprints':{'available':False,'scope_sha256':config['sha256'],
                'observed_scope_sha256':observed,'source_sha256':case.source_sha256,'index_hash':index.index_hash,
                'module_inputs':snapshot_static_module_input(job.get('static_module_evidence'),job_path.parent),
                'unavailable_file':str(error.filename) if error and error.filename else None,'reason_code':reason},
                'required_tables':{},'errors':{d.dataset_id:reason for d in requested_datasets},
                'metadata_requests':requests,'summary':{'datasets':{d.dataset_id:{'state':'pending',
                    'reason_codes':[reason],'dependency_closure_verified':False,'business_approved':False} for d in requested_datasets}}}
        if evidence_tasks:
            # The ordinary loader's explicit unavailable index is not a real
            # conflicting catalog version; retain its guaranteed CPT delivery.
            view_scope=unavailable_scope('source_view_scope_index_unavailable')
        else:
            try:
                view_scope=load_source_view_scope(config,job_path.parent,
                    module_config=job.get('static_module_evidence'),index=index,source_sha256=case.source_sha256,
                    report_id=job['report_id'],dataset_ids=[d.dataset_id for d in datasets],
                    table_budget=job.get('table_budget',20),max_schema_records=job.get('max_schema_records',5000))
            except OSError as error:
                view_scope=unavailable_scope('source_view_scope_metadata_unavailable',error)
        scope_errors=dict(view_scope['errors'])
        metadata_requests=[deepcopy(row) for row in view_scope['metadata_requests'] if row['dataset_id'] in requested_ids]
    def scope_pending(dataset_id,reason):
        scope_errors[dataset_id]=reason
        preparation_errors[dataset_id]=reason
        view_scope['summary']['datasets'][dataset_id].update(state='pending',reason_code=reason)
        request={'dataset_id':dataset_id,'reason_code':reason,'owner':'framework_manager','requires_company_answer':False}
        if request not in metadata_requests:metadata_requests.append(request)
    retriever=EnterpriseEvidenceRetriever(index,{},retrieval_budget=job['retrieval_budget'],
        table_budget=job.get('table_budget',20),max_schema_records=job.get('max_schema_records',5000))
    candidates_by_id={};preparation_errors={}
    for d in requested_datasets:
        if d.dataset_id in scope_errors:
            preparation_errors[d.dataset_id]=scope_errors[d.dataset_id];continue
        options={'required_table_refs':view_scope['required_tables'][d.dataset_id]} if view_scope and d.dataset_id in view_scope['required_tables'] else {}
        try:
            candidate=retriever.retrieve_dataset(job['report_id'],d,request_text=job.get('source_report_name',case.source_name),**options)
            if index.config.get('physical_namespace_bindings') is not None:
                from report_agent.reporting.namespace_binding import validate_namespace_evidence
                try:
                    validate_namespace_evidence(index.config['physical_namespace_bindings'],candidate.schema_refs)
                except ValueError as error:
                    reason='physical_namespace_evidence_unavailable'
                    preparation_errors[d.dataset_id]=reason
                    scope_errors[d.dataset_id]=reason
                    request={'dataset_id':d.dataset_id,'reason_code':reason,
                        'owner':'framework_manager','requires_company_answer':False}
                    metadata_requests.append(request)
                    technical_tasks.append({'kind':reason,**request,'message':str(error)})
                    if view_scope and d.dataset_id in view_scope['summary']['datasets']:
                        view_scope['summary']['datasets'][d.dataset_id].update(state='pending',reason_code=reason)
                    continue
            candidates_by_id[d.dataset_id]=candidate
        except ValueError as error:
            preparation_errors[d.dataset_id]=str(error)
            if options:scope_pending(d.dataset_id,'source_view_selection_budget_or_schema_unavailable')
    preparation_manifest={key:{'schema_records':len(c.schema_refs),
        'tables':sum(r.startswith('schema:u9:table:') for r in c.schema_refs),
        'snapshot_hash':c.snapshot_hash} for key,c in candidates_by_id.items()}
    from report_agent.migration.static_module_input import snapshot_static_module_input, dataset_static_module_evidence, static_module_summary
    module_config = job.get('static_module_evidence')
    module_fingerprint = snapshot_static_module_input(module_config, job_path.parent)
    module_summaries = {}
    for dataset_id, candidate_set in candidates_by_id.items():
        _, summary = dataset_static_module_evidence(module_config, job_path.parent, index, candidate_set,
            table_budget=job.get('table_budget',20), max_schema_records=job.get('max_schema_records',5000))
        if summary is not None:
            module_summaries[dataset_id] = summary
            if summary['state'] == 'unavailable':
                technical_tasks.append({'kind':'static_module_evidence_unavailable','dataset_id':dataset_id,
                    'owner':'framework_manager','requires_company_answer':False,'error_type':summary['error_type']})
                if view_scope and dataset_id in view_scope['required_tables']:
                    scope_pending(dataset_id,'source_view_static_evidence_unavailable')
    if view_scope:
        for dataset_id,candidates in candidates_by_id.items():
            if dataset_id in view_scope['summary']['datasets']:
                view_scope['summary']['datasets'][dataset_id].update(selection_snapshot_hash=candidates.snapshot_hash,
                    selected_schema_refs_sha256=_sha(json.dumps(list(candidates.schema_refs),sort_keys=True).encode()),
                    selected_table_refs=[ref for ref in candidates.schema_refs if ref.startswith('schema:u9:table:')])
        technical_tasks.extend({'kind':'source_view_metadata_required',**row} for row in metadata_requests)
    scope_all_blocked=bool(requested_datasets) and all(d.dataset_id in scope_errors for d in requested_datasets)
    if scope_all_blocked:policy={**policy,'enabled':False,'max_revisions':0}
    if snapshot_static_module_input(module_config, job_path.parent) != module_fingerprint:
        raise ValueError('Static module frozen input changed during preflight')
    module_summary = {'configured':module_config is not None,'scope':'initial_candidate_preflight','datasets':module_summaries}
    from core.semantics.source_context import validate_source_context
    source_semantic_context = validate_source_context(index.config.get('source_semantic_context'),
                                                       [record.ref_id for record in index.records])
    requirements,guides,guidance_fingerprints,guidance_tasks=_load_declared_source_guidance(job,job_path)
    semantic_snapshot=None
    if job.get('semantic_knowledge_file'):
        from report_agent.knowledge.migration import retrieve_migration_knowledge
        knowledge_path=path('semantic_knowledge_file')
        knowledge_bytes=_metadata_snapshot(knowledge_path)
        knowledge_request=json.loads(knowledge_bytes.decode('utf-8-sig'))
        knowledge_request['database']=str((knowledge_path.parent/knowledge_request['database']).resolve())
        semantic_snapshot=retrieve_migration_knowledge(knowledge_request,job['report_id'],record_use=False)
        guides.extend(semantic_snapshot['guides'])
        guidance_fingerprints['semantic_knowledge_file']=_sha(knowledge_bytes)
    if requirements:
        ref='requirements:'+_sha(requirements.encode())
        guides.append({'id':ref,'report_id':job['report_id'],'roles':['requirement','planner','worker','monolithic','supervisor','data_expert'],
            'instruction':requirements,'source_refs':[ref],'status':'human_guidance','human_approved':False})
    if any(row.get('report_id')!=job['report_id'] for row in guides):raise ValueError('Human guidance report mismatch')
    # Reuse the actual generation-role serializer before preflight returns or
    # a runtime is constructed. Invalid metadata suppresses new generation,
    # while the existing pending-delivery path still preserves the full CPT.
    from report_agent.skills import skill_context
    guidance_roles=('monolithic','data_expert') if mode is DataPreparationMode.EXPERT else ('monolithic',)
    for role in guidance_roles:
        try:skill_context(role,{'report_id':job['report_id'],'human_guides':guides})
        except (ValueError,TypeError,AttributeError) as error:
            guidance_tasks.append({'kind':'source_guidance_unavailable','metadata_field':'generation_guidance',
                'reason_code':'role_serialization_rejected','role':role,'error_type':type(error).__name__,
                'owner':'framework_manager','requires_company_answer':False})
    technical_tasks.extend(guidance_tasks)
    guidance_blocked=bool(guidance_tasks)
    if guidance_blocked:policy={**policy,'enabled':False,'max_revisions':0}
    code_root=Path(__file__).resolve().parents[2]
    # Core now owns the shared knowledge policy and registered-source gate.
    # Keep the existing report_agent keys, adding the actual shared code so an
    # old checkpoint cannot be resumed under changed core behavior.
    implementation={str(p.relative_to(code_root)): _sha(p.read_bytes())
        for package in ('report_agent','core') for p in sorted((code_root/package).rglob('*'))
        if p.is_file() and '__pycache__' not in p.parts and p.suffix in {'.py','.md','.json','.yaml','.yml'}}
    from report_agent.agents.generation_runtime_policy import generation_runtime_policy
    isolation=generation_runtime_policy()
    controls={'model_filesystem_isolation':isolation,'implementation':implementation,'job':job,'source_sha256':case.source_sha256,'index_hash':index.index_hash,
              'static_module_evidence':{'fingerprints':module_fingerprint,'summary':module_summary},
              'semantic_knowledge':deepcopy(semantic_snapshot),
              'source_semantic_context':deepcopy(source_semantic_context),
              'requirements':requirements,'human_guides':guides,'source_output_contracts':contracts,
              'metadata_input_fingerprints':{'source_guidance':guidance_fingerprints,'source_contracts':contract_fingerprint,'evidence':evidence_fingerprint,'feedback_inventory':{'declared_sha256':policy.get('inventory_sha256'),'observed_sha256':inventory_fingerprint,'available':inventory_snapshot is not None},'feedback_transport_config':{'observed_sha256':feedback_transport_sha,'available':feedback_transport_bytes is not None,'state':feedback_transport_state,'runtime_config_sha256':_sha(feedback_transport_bytes) if feedback_transport_bytes is not None else None}},
              'preflight_technical_tasks':deepcopy(technical_tasks)}
    if view_scope:
        controls['source_view_scope']={'fingerprints':view_scope['fingerprints'],'summary':deepcopy(view_scope['summary']),
            'metadata_requests':deepcopy(metadata_requests)}
    input_hash=_sha(json.dumps(controls,ensure_ascii=False,sort_keys=True).encode())
    output=path('output')
    if output==job_path.parent or output in path('source_cpt').parents or output in path('codex_home').parents or path('codex_home') in output.parents:
        raise ValueError('Output must be a separate run directory')
    preflight={'state':'preflight','report_id':job['report_id'],'source_sha256':case.source_sha256,
        'query_scope_mode':scope_mode,'index_hash':index.index_hash,'sql_dataset_count':len(datasets),'input_hash':input_hash,
        'architecture':architecture.value,'preparation':mode.value,'model':job['model'],'evidence_preparation':preparation_manifest,
        'initial_generation_suppressed_for_unavailable_guidance':guidance_blocked,'unprepared_dataset_ids':sorted(preparation_errors), 'static_template_preserved':static_workbook,
        'technical_tasks':technical_tasks,
        'static_module_evidence':module_summary,
        'semantic_knowledge':{'configured':semantic_snapshot is not None,'entry_count':len(semantic_snapshot['entries']) if semantic_snapshot else 0,
            'snapshot_sha256':semantic_snapshot['sha256'] if semantic_snapshot else None,'conflicts':semantic_snapshot['conflicts'] if semantic_snapshot else []},
        'database_accessed':False,'sql_executed':False,'human_approved':False,'codex_invoked':False}
    if view_scope:
        preflight.update(source_view_scope=deepcopy(view_scope['summary']),metadata_requests=deepcopy(metadata_requests),
            initial_generation_suppressed_for_source_view_scope=scope_all_blocked)
    if selection_configured:
        preflight.update(generation_dataset_ids=[dataset.dataset_id for dataset in requested_datasets],
            not_requested_dataset_ids=[dataset.dataset_id for dataset in not_requested_datasets])
    if source_semantic_context is not None:
        preflight['source_semantic_context'] = {'sha256':source_semantic_context['sha256'],
            **{key:len(source_semantic_context[key]) for key in ('topics','field_bindings','variants','view_context')}}
    if not live:return preflight
    # Lock beside the output so creation/existence checks are also protected.
    # A persistent lock file is not ownership; the nonblocking OS lock fails
    # before a second caller can initialize a checkpoint or model runtime.
    from report_agent.requirements.workflow import _lock
    output.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
    run_resources.enter_context(_lock(output.parent/('.'+output.name+'.generation.lock')))
    if output.exists() and not resume:raise ValueError('Generation output exists; explicitly resume matching frozen inputs or choose new output')
    output.mkdir(parents=True,exist_ok=True,mode=0o700)
    store=CheckpointStore(output/'checkpoint.json',input_hash=input_hash,controls=controls)
    if selection_configured:
        for dataset in not_requested_datasets:
            if dataset.dataset_id not in store.to_dict()['items']:
                store.record(dataset.dataset_id,{'state':'not_requested','name':dataset.name,
                    'owner':'framework_manager','requires_company_answer':False,
                    'error_type':'GenerationNotRequested','message':'Dataset excluded by frozen generation_dataset_ids; complete template remains pending',
                    'model_calls':0,'generation_tokens':0,'preparation_tokens':0,
                    'generation_usages':[],'preparation_usages':[],'usage_complete':True})
    def capture_declared_feedback():
        if not (job.get('feedback_resolution_file') and job.get('semantic_knowledge_file')):return
        from core.semantics.feedback import capture_generation_feedback
        receipt=capture_generation_feedback(database=knowledge_request['database'],
            resolution_path=path('feedback_resolution_file'),report_id=job['report_id'],
            input_hash=input_hash,output=output,pin=guidance_fingerprints.get('feedback_resolution_file'))
        preflight['feedback_capture']=receipt
        if receipt['state']=='failed':
            technical_tasks.append({'kind':'feedback_capture_failed','owner':'framework_manager',
                'requires_company_answer':False,'receipt_file':receipt['receipt_file'],
                'error_type':receipt.get('error_type',receipt.get('receipt_error_type'))})
    module_terminal_resume = ((module_config is not None or selection_configured) and resume and (output/'result.json').is_file()
        and all(store.to_dict()['items'].get(d.dataset_id,{}).get('state')=='generated' for d in requested_datasets))
    if resume and (feedback_requested or module_terminal_resume):
        terminal=output/'result.json'
        if not terminal.is_file():raise ValueError('Incomplete evidence feedback run requires a new output; prior attempts remain immutable')
        previous=_read(terminal)
        delivered=Path(previous.get('delivery_file',''))
        if previous.get('input_hash')!=input_hash or not delivered.is_file() or _sha(delivered.read_bytes())!=previous.get('delivery_sha256'):
            raise ValueError('Frozen evidence feedback delivery changed')
        capture_declared_feedback()
        if 'feedback_capture' in preflight:
            # Terminal recovery does not replay runtime/transport setup. Keep
            # their saved Manager findings when adding the new capture receipt.
            previous.setdefault('technical_tasks',[])
            for task in technical_tasks:
                if task not in previous['technical_tasks']:previous['technical_tasks'].append(task)
            previous['feedback_capture']=preflight['feedback_capture']
            _write(output/'result.json',previous)
        return previous
    inputs=output/'inputs';inputs.mkdir(exist_ok=True)
    if semantic_snapshot:
        from report_agent.knowledge.store import KnowledgeStore
        if semantic_snapshot['entries']:
            semantic_snapshot['receipt']=KnowledgeStore(knowledge_request['database']).record_use(
                semantic_snapshot['entries'],'migration:'+job['report_id'],knowledge_request['scope'],semantic_snapshot['sha256'])
        _write(inputs/'semantic-knowledge.json',semantic_snapshot)
    (inputs/'source.cpt').write_bytes(raw);index.save(inputs/'evidence-index.json')
    _write(inputs/'human-guides.json',guides);_write(inputs/'job.json',job);_write(inputs/'template-dependencies.json',audit)
    if view_scope:
        if view_scope['fingerprints'].get('available') is not False:
            with (job_path.parent/job['source_view_scope']['file']).open('rb') as stream:scope_raw=stream.read(65537)
            if len(scope_raw)>65536 or _sha(scope_raw)!=job['source_view_scope']['sha256']:raise ValueError('Source view scope fingerprint changed')
            (inputs/'source-view-scope.json').write_bytes(scope_raw)
        else:_write(inputs/'source-view-scope-unavailable.json',view_scope['fingerprints'])
    if contracts:_write(inputs/'source-output-contracts.json',contracts)
    _write(output/'preflight.json',preflight)
    calls=output/'model-inputs';calls.mkdir(exist_ok=True)
    _write(inputs/'evidence-preparation.json',preparation_manifest)
    completed=store.to_dict()['items']
    runtime_initialization_history=_runtime_initialization_history(output,input_hash,case.source_sha256,job['report_id'])
    # Capture after frozen-input/recovery validation and output establishment,
    # before constructing a model runtime. Never add mutable receipts to controls.
    capture_declared_feedback()
    from report_agent.evidence.generation_gaps import generation_gap
    from report_agent.migration.evidence_revision_run import run_revisions,measured_revision_candidates
    feedback_root=output/'evidence-feedback'
    if policy['enabled']:feedback_root.mkdir(exist_ok=True)
    with ExitStack() as resources:
        owned_transport=None
        if policy['enabled'] and evidence_transport is None and policy.get('transport_config'):
            from report_agent.evaluation.catalog_batch import _transport
            config_path=(job_path.parent/policy['transport_config']).resolve()
            _assert_feedback_transport_unchanged(config_path,feedback_transport_sha)
            config_directory=Path(resources.enter_context(tempfile.TemporaryDirectory(prefix='source-feedback-transport-')))
            snapshot=config_directory/'transport.json';snapshot.write_bytes(feedback_transport_bytes);snapshot.chmod(0o600)
            try:
                owned_transport=_transport(snapshot)
                resources.callback(owned_transport.close)
            except ValueError:
                raise
            except Exception as exc:
                technical_tasks.append({'kind':'feedback_transport_unavailable','owner':'framework_manager','error_type':type(exc).__name__,'requires_company_answer':False})
                policy={**policy,'enabled':False,'max_revisions':0}
            if _sha(_metadata_snapshot(snapshot))!=_sha(feedback_transport_bytes):raise ValueError('Feedback transport configuration changed')
            _assert_feedback_transport_unchanged(config_path,feedback_transport_sha)
            if owned_transport is not None:
                if hasattr(owned_transport,'restore_namespace_inventory') and index.config.get('physical_namespace_inventory'):
                    owned_transport.restore_namespace_inventory(index)
                from report_agent.connectors.preview_protocol import PreviewExecutionError,EvidenceTransportUnavailable
                try:
                    owned_transport.preflight()
                    evidence_transport=owned_transport
                except PreviewExecutionError as exc:
                    technical_tasks.append({'kind':'feedback_transport_unavailable','owner':'framework_manager','error_type':type(exc).__name__,'requires_company_answer':False})
                    policy={**policy,'enabled':False,'max_revisions':0}
                except ValueError:
                    raise
                except Exception as exc:
                    technical_tasks.append({'kind':'feedback_transport_unavailable','owner':'framework_manager','error_type':type(exc).__name__,'requires_company_answer':False})
                    policy={**policy,'enabled':False,'max_revisions':0}
                if _sha(_metadata_snapshot(snapshot))!=_sha(feedback_transport_bytes):raise ValueError('Feedback transport configuration changed')
                _assert_feedback_transport_unchanged(config_path,feedback_transport_sha)
        with tempfile.TemporaryDirectory(prefix='evoquery-report-generation-') as workspace:
            client=None;runtime_unavailable=False
            if not guidance_blocked and not scope_all_blocked:
                # Deterministic config validation stays outside the narrow
                # availability catch. Constructor failures cannot be model calls.
                client_config=CodexExecConfig(workspace=Path(workspace),codex_home=path('codex_home'),
                    executable=job.get('codex_executable','codex'),model=job['model'],reasoning_effort=job['reasoning'],
                    timeout_seconds=job.get('timeout_seconds',600),audit_directory=output/'audit',
                    isolate_review_filesystem=isolation['enabled'],
                    review_native_executable=Path(isolation['native_executable']) if isolation['enabled'] else None,
                    filesystem_isolation_backend=isolation.get('backend'))
                runtime_error=None
                try:runtime=CodexExecClient(client_config)
                except RetryableGenerationError as error:runtime_error=error
                except GenerationError:
                    raise
                except (OSError,RuntimeError,ImportError) as error:runtime_error=error
                if runtime_error is not None:
                    runtime_unavailable=True
                    _record_runtime_initialization_failure(output,input_hash,case.source_sha256,job['report_id'],runtime_error,runtime_initialization_history)
                    policy={**policy,'enabled':False,'max_revisions':0}
                    technical_tasks.append({'kind':'generation_runtime_unavailable','error_type':_runtime_error_name(runtime_error),
                        'owner':'framework_manager','requires_company_answer':False})
                else:
                    if 'total_token_admission_limit' in job:
                        from report_agent.agents.token_budget import TokenBudgetClient
                        runtime=TokenBudgetClient(runtime,job['total_token_admission_limit'])
                    semantic_guard=None
                    if semantic_snapshot is not None and knowledge_request.get('business_context') is not None:
                        from core.semantics.consumer_definitions import assert_current_definition_snapshot
                        def semantic_guard():
                            return assert_current_definition_snapshot(knowledge_request['database'],knowledge_request['business_context'],
                                semantic_snapshot.get('business_definitions',[]),semantic_snapshot.get('business_conflicts',[]))
                    client=_RecordedClient(runtime,calls,semantic_guard=semantic_guard)
            for dataset in datasets:
                if dataset.dataset_id not in requested_ids:continue
                if completed.get(dataset.dataset_id,{}).get('state')=='generated':continue
                if dataset.dataset_id in scope_errors:
                    if dataset.dataset_id not in completed:
                        store.record(dataset.dataset_id,{'state':'failed','name':dataset.name,
                            'error_type':('PhysicalNamespaceEvidenceUnavailable' if scope_errors[dataset.dataset_id]=='physical_namespace_evidence_unavailable' else 'SourceViewScopeUnavailable'),'message':scope_errors[dataset.dataset_id],
                            'metadata_requests':[row for row in metadata_requests if row['dataset_id']==dataset.dataset_id],
                            'owner':'framework_manager','requires_company_answer':False,'model_calls':0,
                            'generation_tokens':0,'preparation_tokens':0,'usage_complete':True})
                    continue
                if guidance_blocked or runtime_unavailable:
                    # Startup unavailability is a new top-level condition, not
                    # permission to erase prior failed usage or attempt history.
                    if dataset.dataset_id in completed:continue
                    store.record(dataset.dataset_id,{'state':'failed','name':dataset.name,
                        'error_type':'SourceGuidanceUnavailable' if guidance_blocked else 'GenerationRuntimeUnavailable',
                        'message':'Declared source guidance unavailable; new generation not attempted' if guidance_blocked else 'Model runtime unavailable before invocation; new generation not attempted',
                        'generation_tokens':0,'preparation_tokens':0,'usage_complete':True,
                        'guidance_unavailable_fields':[task['metadata_field'] for task in guidance_tasks]})
                    continue
                print('GENERATING_DATASET '+dataset.dataset_id+' '+dataset.name,flush=True)
                candidates=None
                try:
                    definition=definitions[dataset.dataset_id]
                    source={'dataset_id':dataset.dataset_id,'dataset_name':dataset.name,'source_sql':dataset.source_sql,
                        'source_scope_contract':source_scope_contract(dataset.source_sql),
                        'source_report_name':job.get('source_report_name',case.source_name),
                        'source_sql_sha256':dataset.sql_sha256,'source_parameters':list(dataset.parameters),
                        'source_table_refs':list(dataset.table_refs),'source_connection':{'name':dataset.connection_name,
                            'kind':'finereport_named_connection','physical_database_verified':False},
                        'source_template_field_bindings': {
                            'origin':'original-cpt-structured-bindings',
                            'source_cpt_sha256':case.source_sha256,'source_sql_sha256':dataset.sql_sha256,
                            'dataset_name':dataset.name,
                            'fields':[{k:ref[k] for k in ['column_name','scope','sheet_name']}
                                      for ref in audit['field_references']
                                      if ref['name']==dataset.name and ref['resolution']=='resolved'],
                            'complete':False,'database_schema_verified':False,
                            'scope':'Structured CPT references only; not a complete source SQL field closure or a verified U9 mapping.'},
                        'source_template_notes':{'origin':'original-cpt-authored-literals','source_sha256':case.source_sha256,
                            'scope':audit['template_literal_scope'],'sheets':[{'sheet_name':name,'literal_text':audit['template_literals'].get(name,[])}
                                for name in definition['direct_sheet_names']]}}
                    if dataset.name in contracts:
                        from report_agent.reporting.template_output_scope import required_output_columns
                        source.update(source_output_contract=contracts[dataset.name],source_output_columns=required_output_columns(contracts[dataset.name]))
                    if index.config.get('physical_namespace_bindings') is not None:
                        source['catalog_execution_policy']={'kind':'registered_namespace_aliases',
                            'instruction':'Use the visible flat dbo aliases; the deterministic compiler binds registered physical namespaces. Do not invent database/server qualifiers.'}
                    from report_agent.ingestion.effective_parameters import resolve_effective_parameters
                    try:source['source_effective_parameters']=resolve_effective_parameters(raw,dataset.name)
                    except ValueError:source['source_effective_parameters']={'state':'unresolved','business_approved':False}
                    refs_by_hash={};module_context_audits=[]
                    def attempt(current_index,revision):
                        nonlocal candidates
                        current_retriever=EnterpriseEvidenceRetriever(current_index,{},retrieval_budget=job['retrieval_budget'],
                            table_budget=job.get('table_budget',20),max_schema_records=job.get('max_schema_records',5000))
                        if revision:
                            candidates=measured_revision_candidates(current_index,job['report_id'],table_budget=job.get('table_budget',20),
                                max_schema_records=job.get('max_schema_records',5000),retrieval_budget=job['retrieval_budget'])
                        else:
                            options={'required_table_refs':view_scope['required_tables'][dataset.dataset_id]} if view_scope and dataset.dataset_id in view_scope['required_tables'] else {}
                            candidates=current_retriever.retrieve_dataset(job['report_id'],dataset,request_text=job.get('source_report_name',case.source_name),**options)
                            if view_scope and dataset.dataset_id in view_scope['required_tables'] and candidates.snapshot_hash!=candidates_by_id[dataset.dataset_id].snapshot_hash:
                                raise ValueError('Source view candidate selection changed after preflight')
                        refs_by_hash[current_index.index_hash]=candidates.schema_refs
                        catalog=model_record_catalog(current_index,candidates.schema_refs)
                        if snapshot_static_module_input(module_config, job_path.parent) != module_fingerprint:
                            raise ValueError('Static module frozen input changed before generation')
                        module_bundle, current_module_summary = dataset_static_module_evidence(
                            module_config, job_path.parent, current_index, candidates,
                            table_budget=job.get('table_budget',20),max_schema_records=job.get('max_schema_records',5000))
                        if (snapshot_static_module_input(module_config, job_path.parent) != module_fingerprint or
                                (revision == 0 and current_module_summary != module_summaries.get(dataset.dataset_id))):
                            raise ValueError('Static module frozen input mismatch')
                        context_audit = None
                        if module_config is not None:
                            context_audit = {'revision':revision,'index_hash':current_index.index_hash,
                                'scope':'prepared_role_context_not_invocation_receipt','candidate':current_module_summary}
                            if mode is DataPreparationMode.EXPERT:
                                context_audit['data_expert']=static_module_summary(module_bundle)
                            module_context_audits.append(context_audit)
                            if current_module_summary['state']=='unavailable':
                                task={'kind':'static_module_evidence_unavailable','dataset_id':dataset.dataset_id,
                                    'revision':revision,'owner':'framework_manager','requires_company_answer':False,
                                    'error_type':current_module_summary['error_type']}
                                if task not in technical_tasks:technical_tasks.append(task)
                        expert=build_codex_data_expert(client,job['report_id'],job.get('retry_budget',1),record_catalog=catalog,
                            private_source={**source,'human_guides':guides},runtime_observations=current_index.config.get('runtime_observations'),
                            static_module_evidence=module_bundle) if mode is DataPreparationMode.EXPERT else None
                        preparation=EvidencePreparationService(current_retriever,expert).prepare_candidates(mode,candidates,dataset.name+'\n'+requirements)
                        if view_scope and mode is DataPreparationMode.EXPERT and dataset.dataset_id in view_scope['required_tables']:
                            from report_agent.evidence.models import EvidencePack
                            pack=preparation.pack
                            refs=current_retriever.complete_schema_refs(candidates,tuple(set(pack.selected_schema_refs)|set(view_scope['required_tables'][dataset.dataset_id])))
                            preparation=replace(preparation,pack=EvidencePack.from_expert(candidates,selected_schema_refs=refs,
                                selected_mapping_refs=pack.selected_mapping_refs,selected_skill_refs=pack.selected_skill_refs,
                                unresolved_questions=pack.unresolved_questions,evidence_refs=pack.evidence_refs))
                        context=CodexAgentContext(report_id=job['report_id'],source_mode='migration',target_system='U9',
                            source_report_id='private:'+case.source_sha256+':'+dataset.dataset_id,
                            evidence={'record_catalog':catalog,'runtime_observations':current_index.config.get('runtime_observations'),
                                **({'source_semantic_context':source_semantic_context} if source_semantic_context is not None else {}),
                                **({'static_module_evidence':module_bundle} if module_bundle is not None else {})},
                            evidence_pack=preparation.pack,private_source=source,max_rows=job['max_rows'],
                            retry_budget=job.get('retry_budget',1),human_guides=tuple(guides),query_scope_mode=scope_mode)
                        if context_audit is not None:
                            context_audit['monolithic']=static_module_summary(context.to_dict('monolithic')['evidence'].get('static_module_evidence'))
                        try:
                            result=CodexVariantFactory(client,context).build(architecture).run(VariantContext(
                                run_id='report:'+input_hash+':'+dataset.dataset_id+':revision'+str(revision)+':'+current_index.index_hash,report_id=job['report_id'],
                                request_text=('将此数据集从U8迁移至U9，保留输出字段、参数、完整业务行范围和含义；生成只读报表SQL，预览行预算由独立包装限制，不执行数据库。\n' if scope_mode==REPORT_SCOPE_MODE else '将此数据集从U8迁移至U9，保留输出字段、参数和业务含义；仅生成有界只读T-SQL，不执行数据库。\n')+dataset.name+'\n'+requirements))
                            if result.bundle.review_evidence.verdict in {'fail','blocked'}:
                                from report_agent.agents.base import RetryableGenerationError
                                error=RetryableGenerationError('Generation-side review blocked this dataset',artifact=result.bundle,validation_error='generation_side_review_blocked')
                                error.usages=result.usages;error.usage_complete=result.usage_complete
                                error.safe_review_sql=result.bundle.sql_candidate.sql
                                raise error
                        except Exception as error:
                            error.preparation_tokens=preparation.total_tokens
                            error.preparation_usages=preparation.usages
                            error.usage_complete=getattr(error,"usage_complete",False) and preparation.usage_complete
                            raise
                        return {'state':'generated','name':dataset.name,'sql':result.bundle.sql_candidate.sql,
                            'bundle':json_safe(result.bundle),'evidence_pack':preparation.pack.to_dict(),
                            'schema_refs':list(candidates.schema_refs),
                            'physical_namespace_bindings':current_index.config.get('physical_namespace_bindings'),
                            'generation_tokens':result.total_tokens,
                            'preparation_tokens':preparation.total_tokens,'preparation_usages':[asdict(u) for u in preparation.usages],
                            'usage_complete':result.usage_complete and preparation.usage_complete,
                            'generation_usages':[asdict(u) for u in result.usages]}
                    def recover(error,current_index):
                        refs=refs_by_hash.get(current_index.index_hash,())
                        retained=recover_safe_rejected_sql(error,refs,job)
                        if not retained and getattr(error,'safe_review_sql',None):
                            try:
                                compile_finereport_query(error.safe_review_sql,refs,job['max_rows'],parameter_types=job.get('parameter_types'),query_scope_mode=scope_mode)
                                retained=error.safe_review_sql
                            except Exception:pass
                        return {'name':dataset.name,'safe_rejected_sql':retained,'schema_refs':list(refs),
                            'physical_namespace_bindings':current_index.config.get('physical_namespace_bindings')} if retained else None
                    service=None
                    if policy['enabled'] and evidence_transport is not None:
                        from report_agent.evidence.preparation_feedback import EvidenceFeedbackService
                        service=EvidenceFeedbackService(client,inventory_snapshot,evidence_transport,feedback_root/dataset.dataset_id,
                            table_budget=job.get('table_budget',20),max_schema_records=job.get('max_schema_records',5000),
                            retrieval_budget=job['retrieval_budget'],max_probes=policy['max_probes'],max_samples=policy['max_samples'])
                    def revise(current_index,decision,revision):
                        return service.revise(current_index,source={**source,'report_id':job['report_id'],
                            'human_guides':guides,'source_cpt_sha256':case.source_sha256,
                            'active_schema_refs':list(refs_by_hash.get(current_index.index_hash,()))},rejection=decision,revision=revision)
                    checkpoint_dir=feedback_root/dataset.dataset_id if policy['enabled'] else output/'generation-attempts'/dataset.dataset_id
                    checkpoint_dir.mkdir(parents=True,exist_ok=True)
                    def checkpoint(value):
                        if module_config is not None:value['static_module_contexts']=deepcopy(module_context_audits)
                        _write(checkpoint_dir/'generation-attempts.json',value)
                    row,final_index=run_revisions(index,attempt=attempt,revise=revise if service else None,
                        max_revisions=policy['max_revisions'],checkpoint=checkpoint,
                        gap_decision=lambda error=None,**kw:generation_gap(error,source=source,**kw),recover=recover)
                    row.setdefault('name',dataset.name)
                    if module_config is not None:row['static_module_contexts']=deepcopy(module_context_audits)
                    store.record(dataset.dataset_id,row)
                except Exception as error:
                    row={'state':'failed','name':dataset.name,'error_type':type(error).__name__,'message':str(error)}
                    if candidates is not None:
                        recovered=recover_safe_rejected_sql(error,candidates.schema_refs,job)
                        if recovered:row['safe_rejected_sql']=recovered
                    usages=getattr(error,'usages',())
                    if usages:
                        row.update(generation_tokens=sum(u.total_tokens for u in usages),
                                   generation_usages=[asdict(u) for u in usages],usage_complete=getattr(error,'usage_complete',False))
                    store.record(dataset.dataset_id,row)
        items=store.to_dict()['items'];missing=[d.dataset_id for d in datasets if items.get(d.dataset_id,{}).get('state')!='generated']
        missing += [row['scope_id'] for row in nested_scopes]
        missing += [row['source_dataset_id'] for row in scopes if row['top_level'] and row['source_dataset_id'] not in {d.dataset_id for d in datasets}]
        result={**preflight,'state':'static_report_delivered' if static_workbook else 'generation_blocked' if missing else 'candidate_generated','codex_invoked':bool(list((output/'audit').glob('**/*.json'))),'model_attempted':bool(list(calls.glob('*.json'))),
                'missing_dataset_ids':missing,'candidate_generated':False,
                'independent_review_passed':False,'finereport_render_verified':False,
                'generation_tokens':sum(row.get('generation_tokens',0) for row in items.values())+sum(event['known_tokens'] for event in runtime_initialization_history),
                'runtime_initialization_attempts':runtime_initialization_history,
                'runtime_initialization_known_tokens':sum(event['known_tokens'] for event in runtime_initialization_history),
                'runtime_initialization_usage_complete':all(event['usage_complete'] for event in runtime_initialization_history),
                'preparation_tokens':sum(row.get('preparation_tokens',0) for row in items.values()),
                # Token-accounting completeness is independent of SQL/interface
                # completion. A rejected call can have fully known billed usage;
                # unknown/missing per-attempt accounting remains conservative.
                'usage_complete':all(row.get('usage_complete',False) is True for row in items.values()) and all(event['usage_complete'] for event in runtime_initialization_history)}
        if not missing and datasets:
            try:
                all_refs=tuple(row.ref_id for row in index.records if row.ref_id.startswith('schema:u9:'))
                queries={d.name:compile_finereport_query(items[d.dataset_id]['sql'],items[d.dataset_id].get('schema_refs',all_refs),job['max_rows'],
                            parameter_types=job.get('parameter_types'),query_scope_mode=scope_mode,
                            namespace_bindings=items[d.dataset_id].get('physical_namespace_bindings')) for d in datasets}
                candidate=build_original_migration(raw,queries,{name:job['target_connection'] for name in queries})
                target=output/'candidate.cpt'
                if target.exists() and target.read_bytes()!=candidate:raise ValueError('Existing candidate differs; use a new run directory')
                if not target.exists():target.write_bytes(candidate)
                result.update(candidate_generated=True,candidate_sha256=_sha(candidate),candidate_file=str(target),template_preserved=True)
            except Exception as error:
                result.update(state='generation_blocked',assembly_error={'type':type(error).__name__,'message':str(error)})
        all_refs=tuple(sorted({row.ref_id for row in index.records if row.ref_id.startswith('schema:u9:')} |
            {ref for item in items.values() for ref in item.get('schema_refs',())}))
        result.update(deliver_partial_report(raw,datasets,audit,items,contracts,
            {**job,'delivery_technical_tasks':technical_tasks},output,all_refs))
        result['evidence_feedback_requested']=feedback_requested
        result['evidence_feedback_enabled']=policy['enabled']
        result['evidence_revisions']=sum(len(row.get('evidence_feedback',{}).get('revisions',[])) for row in items.values())
        result['evidence_probe_receipts']=sum(r.get('receipt_count',0) for item in items.values() for r in item.get('evidence_feedback',{}).get('revisions',[]))
        result['evidence_queries_attempted']=sum(r.get('query_attempts',0) for item in items.values() for r in item.get('evidence_feedback',{}).get('revisions',[]))
        result['database_accessed']=bool(owned_transport is not None or result['evidence_queries_attempted'])
        result['sql_executed']=bool(result['evidence_queries_attempted'])
        result['executed_sql_scope']='bounded source-only evidence probes; generated business SQL not executed'
        _write(output/'result.json',result)
        return result
