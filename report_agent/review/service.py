"""Start only this Linux review deployment; never replace another running site."""
import hashlib
import http.cookiejar
import json
import os
from contextlib import contextmanager
from pathlib import Path
import socket
import subprocess
import sys
import time
import urllib.parse
import urllib.request

from .publisher import private_json,read_json


def _load(path):
    path=Path(path).resolve();root=path.parent;deployment=read_json(path)
    if deployment.get('format')!='evoquery.review-deployment.v1':
        raise ValueError('Unsupported deployment record')
    expected={'server':root/'release/app/server.py','site':root/'release/site',
              'runtime_config':root/'private/runtime.json'}
    if any(Path(deployment[key]).resolve()!=value for key,value in expected.items()):
        raise ValueError('Deployment paths do not match the staged release')
    if type(deployment['port']) is not int or not 1<=deployment['port']<=65535:
        raise ValueError('Invalid deployment port')
    manifest=read_json(root/'release/release-manifest.json')
    for name,digest in manifest['files'].items():
        source=root/'release'/name
        if not source.resolve().is_relative_to(root/'release') or source.is_symlink():
            raise ValueError('Invalid release asset')
        if hashlib.sha256(source.read_bytes()).hexdigest()!=digest:
            raise ValueError('Release fingerprint mismatch')
    built=read_json(root/'release/site/build-manifest.json')
    if (manifest['candidate_sha256']!=deployment['candidate_sha256'] or
        built['candidate_sha256']!=deployment['candidate_sha256'] or
        built['candidate_key']!=deployment['candidate_key']):
        raise ValueError('Candidate identity mismatch')
    runtime=read_json(expected['runtime_config'])
    if Path(runtime['REVIEW_ROOT']).resolve()!=expected['site'] or Path(runtime['REVIEW_DB']).resolve()!=Path(deployment['database']).resolve():
        raise ValueError('Runtime paths do not match deployment')
    return path,deployment,runtime


def _command(deployment):
    return [sys.executable,deployment['server'],'--config',deployment['runtime_config'],
            '--port',str(deployment['port'])]


def _matches(state,command):
    pid=state.get('pid')
    if type(pid) is not int or pid<=0 or state.get('command')!=command:
        return False
    try:
        values=Path('/proc',str(pid),'cmdline').read_bytes().rstrip(b'\0').split(b'\0')
        return [os.fsdecode(v) for v in values]==command
    except OSError:
        return False


def probe(deployment,runtime,*,port=None):
    """Read-only HTTP check. Never inserts a test answer into a live opinion DB."""
    client=urllib.request.build_opener(urllib.request.ProxyHandler({}),
        urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
    base='http://127.0.0.1:'+str(port if port is not None else deployment['port'])
    with client.open(base+'/health',timeout=4) as response:
        if response.read(16)!=b'ok':raise ValueError('Review health endpoint failed')
    credentials=urllib.parse.urlencode({'username':runtime['REVIEW_USER'],
                                       'password':runtime['REVIEW_PASSWORD']}).encode()
    with client.open(urllib.request.Request(base+'/login',data=credentials),timeout=4) as response:
        response.read(1024*1024)
    key=urllib.parse.quote(deployment['candidate_key'],safe='')
    with client.open(base+'/'+key+'/candidate.cpt',timeout=8) as response:
        content=response.read(128*1024*1024+1)
    if hashlib.sha256(content).hexdigest()!=deployment['candidate_sha256']:
        raise ValueError('Authenticated candidate fingerprint mismatch')
    return {'health':'ok','authenticated_candidate_verified':True,
            'native_preview_checked':False,'business_validation_performed':False}


def status(path):
    path,deployment,runtime=_load(path)
    state_path=path.parent/'private/service.json'
    state=read_json(state_path) if state_path.exists() else {}
    matches=_matches(state,_command(deployment))
    result={'report_id':deployment['report_id'],'port':deployment['port'],
            'candidate_sha256':deployment['candidate_sha256'],'process_matches':matches,'ready':False}
    if matches:
        try:result.update(probe(deployment,runtime),ready=True,pid=state['pid'])
        except Exception as error:result['check_error_type']=type(error).__name__
    return result


@contextmanager
def _deployment_lock(path):
    import fcntl
    descriptor=os.open(Path(path).parent/'private/start.lock',os.O_WRONLY|os.O_CREAT,0o600)
    with os.fdopen(descriptor,'wb') as lock:
        try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:raise ValueError('Another start is already managing this deployment') from None
        try:yield
        finally:fcntl.flock(lock,fcntl.LOCK_UN)


def start(path):
    if not sys.platform.startswith('linux'):
        raise ValueError('Background service management requires Linux; use serve_review_portal.py elsewhere')
    _load(path)
    with _deployment_lock(path):
        return _start_locked(path)


def _start_locked(path):
    path,deployment,runtime=_load(path)
    existing=status(path)
    if existing['process_matches']:
        if not existing['ready']:raise ValueError('Recorded service is running but not ready; inspect its private log')
        return {**existing,'reused_existing_process':True}
    # Fail on occupied ports without contacting or terminating their owners.
    with socket.socket() as listener:
        # HTTPServer uses reuse-address too; TIME_WAIT is not a live owner.
        # This still rejects another listening server (no SO_REUSEPORT).
        listener.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)
        listener.bind(('127.0.0.1',deployment['port']))
    private=path.parent/'private';state_path=private/'service.json'
    if state_path.exists():
        # Preserve the old stopped-process record; do not overwrite its history.
        state_path.rename(private/('service-stopped-'+str(time.time_ns())+'.json'))
    command=_command(deployment)
    log_path=private/'service.log'
    descriptor=os.open(log_path,os.O_WRONLY|os.O_APPEND|os.O_CREAT,0o600)
    with os.fdopen(descriptor,'ab') as log:
        process=subprocess.Popen(command,stdin=subprocess.DEVNULL,stdout=log,stderr=log,
                                 start_new_session=True,cwd=path.parent)
    try:
        # Persist ownership before polling so an interrupted caller can recover it.
        private_json(state_path,{'pid':process.pid,'command':command,'port':deployment['port']})
        for _ in range(40):
            if process.poll() is not None:raise RuntimeError('Review process exited; inspect private/service.log')
            try:
                result=probe(deployment,runtime)
                return {**result,'ready':True,'pid':process.pid,'port':deployment['port'],
                        'report_id':deployment['report_id'],'candidate_sha256':deployment['candidate_sha256'],
                        'reused_existing_process':False}
            except (OSError,ValueError):time.sleep(0.25)
        raise RuntimeError('Review startup verification timed out; inspect private/service.log')
    except BaseException:
        # Only this new child is ours to stop. Existing sites/databases stay intact.
        if process.poll() is None:
            process.terminate()
            try:process.wait(timeout=5)
            except subprocess.TimeoutExpired:process.kill();process.wait(timeout=5)
        raise
