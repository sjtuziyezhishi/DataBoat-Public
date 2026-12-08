"""Deploy one explicitly approved administrator, separately from existing bots.

No employee authorization is inferred from the app's availability or department.
"""
import argparse
import fcntl
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parent


def private_write(path, value):
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)


def probe_matches(argv, cwd, credentials, state):
    """Match only the known diagnostic script and both exact private paths."""
    def resolved(value):
        return (Path(cwd) / value).resolve()
    if len(argv) < 2 or Path(argv[0]).name not in ("python", "python3", "python3.10"):
        return False
    rest = argv[1:]
    if rest and rest[0] == "-B":
        rest = rest[1:]
    if len(rest) != 5 or resolved(rest[0]) != ROOT / "connect_feishu.py":
        return False
    if rest[1] != "--credentials" or rest[3] != "--state":
        return False
    return resolved(rest[2]) == credentials and resolved(rest[4]) == state


def stop_probe(credentials, state):
    if not Path('/proc').is_dir():
        raise RuntimeError('company_linux_required')
    matches = []
    for item in Path('/proc').iterdir():
        if not item.name.isdigit():
            continue
        try:
            if item.stat().st_uid != os.getuid():
                continue
            argv = (item / 'cmdline').read_bytes().decode().rstrip('\0').split('\0')
            cwd = (item / 'cwd').resolve(strict=True)
            if probe_matches(argv, cwd, credentials, state):
                matches.append(int(item.name))
        except (OSError, UnicodeError):
            continue
    if len(matches) > 1:
        raise RuntimeError('multiple_company_probes_found')
    for pid in matches:
        os.kill(pid, signal.SIGTERM)
    lock_path = Path(str(state) + '.worker.lock')
    with lock_path.open('a') as handle:
        end = time.monotonic() + 10
        while True:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return
            except BlockingIOError:
                if time.monotonic() >= end:
                    raise RuntimeError('company_probe_still_running')
                time.sleep(.1)


def run_checked(command, timeout=60):
    result = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, timeout=timeout)
    if result.returncode:
        # Never echo arbitrary child stderr/stdout, credentials or SDK URLs.
        raise RuntimeError('command_failed:' + Path(command[2]).name)
    return result.stdout


def prepare(args):
    from backend_connection_api import private_json
    actor = private_json(args.actor)
    creds = private_json(args.credentials)
    if actor.get('app') != creds.get('FEISHU_APP_ID'):
        raise PermissionError('actor_application_mismatch')
    args.output.mkdir(parents=True, exist_ok=True, mode=0o700)
    if args.output.is_symlink():
        raise PermissionError('symlink_output')
    os.chmod(args.output, 0o700)
    command = [sys.executable, '-B', str(ROOT / 'prepare_backend_api.py'),
               '--actor', str(args.actor), '--out-dir', str(args.output),
               '--backend-root', str(args.backend_root), '--valid-until', args.valid_until,
               '--port', str(args.port)]
    run_checked(command)
    private_write(args.output / 'deployment.json', {
        'credentials': str(args.credentials), 'port': args.port,
        'probe_state': str(args.credentials.parent / 'connection-state.json')})
    print(json.dumps({'prepared': True, 'single_admin_only': True,
                      'employees_enabled': False, 'tokens_printed': False}))


def start(args):
    from backend_http_bridge import BackendHTTP
    from backend_connection_api import private_json
    target = args.output
    meta = private_json(target / 'deployment.json')
    credentials = Path(meta['credentials']).resolve()
    config = target / 'service.backend-api.json'
    policy = target / 'backend-api-policy.json'
    client = BackendHTTP(target / 'backend-api-client.json')
    creds = private_json(credentials)
    if creds.get('FEISHU_APP_ID') != client.config['actor']['app']:
        raise PermissionError('actor_application_mismatch')
    # Signature/source check only: neither SQL nor model is invoked.
    try:
        client.request('/v1/health')
    except PermissionError:
        raise
    except Exception:
        if (target / 'server.pid').exists():
            raise RuntimeError('existing_company_api_pid_requires_inspection')
        run_checked([sys.executable, '-B', str(ROOT / 'backend_connection_api.py'),
                     '--policy', str(policy), '--check'])
        log = target / 'server.log'
        fd = os.open(str(log), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, 'a') as stream:
            child = subprocess.Popen([sys.executable, '-B', str(ROOT / 'backend_connection_api.py'),
                                      '--policy', str(policy), '--port', str(meta['port'])],
                                     cwd=ROOT, stdin=subprocess.DEVNULL, stdout=stream,
                                     stderr=stream, start_new_session=True)
        private_write(target / 'server.pid', child.pid)
        deadline = time.monotonic() + 30
        while True:
            if child.poll() is not None:
                raise RuntimeError('company_api_exited_see_private_log')
            try:
                client.request('/v1/health')
                break
            except PermissionError:
                raise
            except Exception:
                if time.monotonic() >= deadline:
                    raise RuntimeError('company_api_not_ready')
                time.sleep(.3)
    run_checked([sys.executable, '-B', str(ROOT / 'run.py'), '--config', str(config),
                 '--credentials', str(credentials), '--check'])
    stop_probe(credentials, Path(meta['probe_state']))
    print(run_checked([sys.executable, '-B', str(ROOT / 'service.py'), 'start',
                       '--config', str(config), '--credentials', str(credentials), '--wait', '30']).strip())


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=('prepare', 'start'))
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--actor', type=Path)
    parser.add_argument('--credentials', type=Path)
    parser.add_argument('--backend-root', type=Path)
    parser.add_argument('--valid-until')
    parser.add_argument('--port', type=int, default=8770)
    args = parser.parse_args()
    for name in ('output', 'actor', 'credentials', 'backend_root'):
        value = getattr(args, name)
        if value is not None:
            setattr(args, name, value.absolute())
    if args.action == 'prepare':
        if not all((args.actor, args.credentials, args.backend_root, args.valid_until)):
            parser.error('prepare requires actor, credentials, backend-root and valid-until')
        prepare(args)
    else:
        start(args)


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        safe_codes = {'company_linux_required', 'multiple_company_probes_found',
                      'company_probe_still_running', 'existing_company_api_pid_requires_inspection',
                      'company_api_exited_see_private_log', 'company_api_not_ready',
                      'command_failed:prepare_backend_api.py', 'command_failed:run.py',
                      'command_failed:service.py', 'command_failed:backend_connection_api.py'}
        code = str(error) if isinstance(error, RuntimeError) and str(error) in safe_codes else 'company_setup_failed'
        print(json.dumps({'completed': False, 'error_type': type(error).__name__, 'error_code': code}))
        raise SystemExit(1)
