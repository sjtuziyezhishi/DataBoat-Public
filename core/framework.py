"""One application dispatcher and private knowledge binding; engines stay compatible."""
import json
from pathlib import Path
from core.execution import digest
from report_agent.requirements.workflow import _write, _lock


def run_html(job_path, **options):
    from report_agent.requirements.workflow import run_job
    return run_job(job_path, **options)


def run_migration(job_path, **options):
    from report_agent.migration.generation_job import generate_report
    return generate_report(job_path, **options)


def run_qa(job_path, **options):
    from apps.data_qa.service import run_job
    return run_job(job_path, **options)


def _read(path):
    value = json.loads(Path(path).read_text(encoding='utf-8-sig'))
    if not isinstance(value, dict):
        raise ValueError('JSON object required')
    return value


# Each adapter retains its existing paths, model choice and durable workflow.
_PATHS = {'source_cpt','evidence_index','output','codex_home','requirements_file',
          'human_guides_file','feedback_resolution_file','semantic_knowledge_file',
          'source_contracts_file','requirement','candidate','index','runtime',
          'confirmation_db','knowledge_db','query_contract','knowledge_request',
          'previous_feedback_file','previous_feedback_context_file','report_directive_contexts_file'}


class Framework:
    def __init__(self, config_path):
        self.path = Path(config_path).resolve()
        config = _read(self.path)
        if set(config) != {'schema_version','knowledge_db','output'} or config['schema_version'] != 1:
            raise ValueError('Explicit framework config version, knowledge_db and output required')
        self.database = (self.path.parent/config['knowledge_db']).resolve()
        if not self.database.is_file():
            raise ValueError('Initialize the private knowledge database first')
        self.output = (self.path.parent/config['output']).resolve()

    def run(self, task_path, **options):
        task_path = Path(task_path).resolve(); task = _read(task_path)
        required={'application','job','knowledge_context'}
        if not required<=set(task) or set(task)-required-{'business_knowledge_context'}:
            raise ValueError('Explicit application, job and knowledge_context required')
        app = task['application']
        engines = {'html_reports':run_html,'report_migration':run_migration,'data_qa':run_qa}
        if app not in engines:
            raise ValueError('Unknown application')
        context = task['knowledge_context']
        # Validate/retrieve before any model or database use; unknown knowledge is not approval.
        from report_agent.knowledge.migration import retrieve_migration_knowledge
        request = {**context, 'database':str(self.database)}
        business_context=task.get('business_knowledge_context')
        if business_context is not None and app!='html_reports':
            request['business_context']=business_context
        retrieve_migration_knowledge(request, 'framework', record_use=False)
        original_path = (task_path.parent/task['job']).resolve()
        original = _read(original_path)
        job = dict(original)
        for key in _PATHS & job.keys():
            if isinstance(job[key],str):
                job[key] = str((original_path.parent/job[key]).resolve())
        if isinstance(job.get('model'),dict):
            job['model'] = dict(job['model'])
            for key in ('workspace','codex_home'):
                if key in job['model']:
                    job['model'][key] = str((original_path.parent/job['model'][key]).resolve())
        if isinstance(job.get('evidence_feedback'),dict):
            job['evidence_feedback'] = dict(job['evidence_feedback'])
            for key in ('inventory_file','transport_config'):
                if job['evidence_feedback'].get(key):
                    job['evidence_feedback'][key] = str((original_path.parent/job['evidence_feedback'][key]).resolve())
        for section, key in (('source_view_scope','file'),('static_module_evidence','manifest_file')):
            if isinstance(job.get(section),dict):
                job[section] = dict(job[section])
                if isinstance(job[section].get(key),str):
                    job[section][key] = str((original_path.parent/job[section][key]).resolve())
        identity = {'application':app,'job_sha256':digest(original),
                    'knowledge_context':context,'knowledge_database':str(self.database),
                    'original_job':str(original_path)}
        if business_context is not None:identity['business_knowledge_context']=business_context
        root = self.output/app/digest(identity)
        if app == 'html_reports':
            if job.get('knowledge_db') and Path(job['knowledge_db']) != self.database:
                raise ValueError('Conflicting knowledge database in HTML job')
            requirement = _read(job['requirement']); runtime = _read(job['runtime'])
            organization = requirement['scope'].get('organization',{})
            if organization.get('state') != 'confirmed' or organization.get('value') != context['organization']:
                raise ValueError('HTML knowledge organization differs from requirement')
            schema = runtime.get('schema_sha256') or digest({'resources':runtime['resources']})
            if runtime['source_id'] != context['source_id'] or schema != context['schema_sha256']:
                raise ValueError('HTML knowledge source/schema differs from runtime')
            if not set(context['scope']) <= {'field:'+f['id'] for f in requirement['fields']}:
                raise ValueError('HTML knowledge scope differs from requested fields')
            job['knowledge_db'] = str(self.database)
            job['knowledge_context'] = context
            if business_context is not None:
                if job.get('business_knowledge_context') not in (None,business_context):
                    raise ValueError('Conflicting business definition context in HTML job')
                from core.semantics.definitions import validate_definition_context
                job['business_knowledge_context']=validate_definition_context(business_context)
        else:
            key = 'semantic_knowledge_file' if app == 'report_migration' else 'knowledge_request'
            if job.get(key):
                prior = _read(job[key]) if isinstance(job[key],str) else dict(job[key])
                base = Path(job[key]).parent if isinstance(job[key],str) else original_path.parent
                prior['database'] = str((base/prior['database']).resolve())
                if prior != request:
                    raise ValueError('Conflicting knowledge retrieval context in application job')
            job[key] = str(root/'knowledge-request.json')
        root.mkdir(parents=True,exist_ok=True,mode=0o700)
        guard = _lock(root/'dispatch.lock')
        try:
            guard.__enter__()
        except OSError:
            return {'state':'task_in_progress','application':app,'binding_sha256':digest(identity),
                    'message':'This task is already running; no model or query was replayed.'}
        try:
            _write(root/'knowledge-request.json',request)
            _write(root/'framework-binding.json',identity)
            _write(root/'job.json',job)
            return engines[app](root/'job.json', **options)
        finally:
            guard.__exit__(None,None,None)


def portal_config(config):
    """Apply an administrator's single shared knowledge path to every portal profile."""
    from copy import deepcopy
    result = deepcopy(config)
    from core.semantics.definitions import validate_definition_context
    for profile in result['profiles'].values():
        if profile.get('business_knowledge_context') is not None:
            profile['business_knowledge_context']=validate_definition_context(profile['business_knowledge_context'])
            bound=profile.get('knowledge_db') or result.get('knowledge_db')
            if not bound or not Path(bound).is_file():
                raise ValueError('Business definition profile requires a registered knowledge database')
    database = result.get('knowledge_db')
    if not database:
        return result  # Historical private configs remain supported.
    database = Path(database).resolve()
    if not database.is_file():
        raise ValueError('Initialize portal knowledge database first')
    for profile in result['profiles'].values():
        if profile.get('knowledge_db') and Path(profile['knowledge_db']).resolve() != database:
            raise ValueError('Conflicting knowledge database in portal profile')
        profile['knowledge_db'] = str(database)
    return result
