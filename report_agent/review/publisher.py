"""Server-local review publishing from explicit private inputs, never chat state."""
import json
import os
from contextlib import closing
from pathlib import Path
import sqlite3

from .iteration import prepare_iteration
from .portal import ReviewPortalConfig
from .release import stage_review_release
from .site import _slug
from .native_install import install_candidate


def read_json(path):
    return json.loads(Path(path).read_text(encoding='utf-8-sig'))


def private_json(path, value):
    """Create a private record without overwriting an existing deployment."""
    path = Path(path)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w', encoding='utf8', newline='\n') as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)


def publish(job_path):
    job_path = Path(job_path).resolve()
    job = read_json(job_path)
    required = {'config', 'output', 'runtime_config', 'iteration', 'port'}
    allowed = required | {'parent_sha256', 'feedback_resolution', 'feedback_archive', 'model_settings'}
    if not isinstance(job, dict) or set(job) - allowed or not required <= set(job):
        raise ValueError('Invalid publish job fields; credentials belong in runtime_config')
    if type(job['iteration']) is not int or job['iteration'] < 1:
        raise ValueError('Invalid review iteration')
    if type(job['port']) is not int or not 1 <= job['port'] <= 65535:
        raise ValueError('Invalid service port')

    def path(key):
        value = job[key]
        if not isinstance(value, str) or not value.strip():
            raise ValueError('Invalid path: ' + key)
        return (job_path.parent / value).resolve()

    output, config_path, runtime_path = path('output'), path('config'), path('runtime_config')
    if output.exists():
        raise ValueError('Publish output already exists; use service start for an existing deployment')
    config, runtime = read_json(config_path), read_json(runtime_path)
    if not config.get('report_id'):
        raise ValueError('A stable report_id is required')
    _slug(config['report_id'])
    site = output / 'release/site'
    for key in ('REVIEW_DB', 'REVIEW_USER', 'REVIEW_PASSWORD', 'REVIEW_SECRET'):
        if not isinstance(runtime.get(key), str) or not runtime[key].strip():
            raise ValueError('Missing private runtime setting: ' + key)
        if runtime[key].startswith('REPLACE_WITH_'):
            raise ValueError('Replace example placeholder before publishing: ' + key)
    runtime = dict(runtime)
    for key in ('REVIEW_DB', 'REVIEW_LIVE_CREDENTIALS', 'REVIEW_REPORTLETS_ROOT'):
        if runtime.get(key):
            runtime[key] = str((runtime_path.parent / runtime[key]).resolve())
            if Path(runtime[key]).is_relative_to(site):
                raise ValueError('Private runtime files must stay outside site')
    if runtime_path.is_relative_to(site):
        raise ValueError('Private runtime config must stay outside site')
    database = Path(runtime['REVIEW_DB'])
    if database.is_relative_to(output):
        raise ValueError('Opinion database must stay outside the versioned publish output')
    binding=database.with_name(database.name+'.report.json')
    def check_binding():
        if binding.exists() and read_json(binding).get('report_id')!=config['report_id']:
            raise ValueError('Opinion database belongs to another report')
    check_binding()
    runtime['REVIEW_ROOT'] = str(site)
    ReviewPortalConfig.from_env(runtime)  # Also validates session lifetime.
    native = config.get('native_template')
    if native:
        credentials = runtime.get('REVIEW_LIVE_CREDENTIALS')
        if not credentials or not Path(credentials).is_file():
            raise ValueError('FineReport requires an existing private credentials file')
        if runtime.get('REVIEW_LIVE_TEMPLATE', native) != native:
            raise ValueError('FineReport template differs from this candidate configuration')
        runtime['REVIEW_LIVE_TEMPLATE'] = native
    elif runtime.get('REVIEW_LIVE_CREDENTIALS'):
        raise ValueError('FineReport credentials configured without a native template')
    if runtime.get('REVIEW_REPORTLETS_ROOT') and (not native or not Path(runtime['REVIEW_REPORTLETS_ROOT']).is_dir()):
        raise ValueError('Native installation needs a template and existing FineReport reportlets directory')

    kwargs = {}
    if job['iteration'] > 1:
        if not all(job.get(key) for key in ('parent_sha256', 'feedback_resolution', 'feedback_archive')):
            raise ValueError('Follow-up requires parent SHA, feedback resolution and independent feedback archive')
        ledger = read_json(path('feedback_resolution'))
        kwargs.update(parent_sha256=job['parent_sha256'],
                      feedback_resolution=path('feedback_resolution'),
                      feedback_archive=path('feedback_archive'),
                      feedback_refs=[entry['feedback_ref'] for entry in ledger['entries']])
    elif any(job.get(k) for k in ('parent_sha256', 'feedback_resolution', 'feedback_archive')):
        raise ValueError('First review cannot disguise follow-up feedback inputs')
    settings = read_json(path('model_settings')) if job.get('model_settings') else None
    output.mkdir(parents=True, mode=0o700)
    try:
        iteration = prepare_iteration(config_path, output/'build', job['iteration'],
                                      model_settings=settings, **kwargs)
        stage_review_release(output/'build/review-site.tar.gz', output/'release')
        native_candidate=None
        if runtime.get('REVIEW_REPORTLETS_ROOT'):
            native_candidate=install_candidate(site/iteration['candidate_key']/'candidate.cpt',
                runtime['REVIEW_REPORTLETS_ROOT'],native,iteration['candidate_sha256'])
        private = output/'private'
        private.mkdir(mode=0o700)
        backup = None
        if database.exists():
            backup = private/'previous-opinions.sqlite3'
            with closing(sqlite3.connect(database.as_uri()+'?mode=ro', uri=True)) as original:
                if original.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
                    raise ValueError('Opinion database integrity check failed')
                with closing(sqlite3.connect(backup)) as copy:
                    original.backup(copy)
            backup.chmod(0o600)
        private_json(private/'runtime.json', runtime)
        database.parent.mkdir(parents=True,mode=0o700,exist_ok=True)
        try:private_json(binding,{'report_id':config['report_id']})
        except FileExistsError:check_binding()
        receipt = {'format':'evoquery.review-deployment.v1', 'report_id':config['report_id'],
                   'iteration':job['iteration'], 'candidate_key':iteration['candidate_key'],
                   'candidate_sha256':iteration['candidate_sha256'],
                   'release_sha256':iteration['release_sha256'],
                   'server':str(output/'release/app/server.py'), 'site':str(site),
                   'runtime_config':str(private/'runtime.json'), 'database':str(database),
                   'backup':str(backup) if backup else None, 'port':job['port'],
                   'service_started':False, 'business_database_accessed':False, 'human_approved':False}
        receipt['native_candidate']=native_candidate
        private_json(output/'deployment.json', receipt)
        return receipt
    except Exception:
        # Preserve failed inputs for diagnosis; never delete evidence or touch old services.
        private_json(output/'publish-failed.json', {'status':'failed', 'service_started':False,
                                                   'old_service_modified':False})
        raise
