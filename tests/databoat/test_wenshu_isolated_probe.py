import hashlib
import importlib
import json
import os
from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest


def implementation():
    try:
        return importlib.import_module('integrations.wenshu_bridge.isolated_probe')
    except ModuleNotFoundError:
        pytest.fail('isolated invalid-subject probe has not been implemented')


def job_data(tmp_path):
    root = tmp_path / 'backend'
    src = root / 'src'
    for name in ['wenshu/__init__.py', 'wenshu/v2/__init__.py', 'wenshu/query/__init__.py']:
        target = src / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text('', encoding='utf-8')
    (src / 'wenshu/query/contracts.py').write_text('class QueryError(Exception): pass\n')
    (src / 'wenshu/v2/context.py').write_text('\n' * 49 + 'def identity(subject, department_id=None):\n if not subject.startswith("local-test:"):\n  raise QueryError("rejected")\n')
    (src / 'wenshu/v2/agent.py').write_text('''from .context import identity
class Agent:
 def __init__(self, question, subject, **kwargs):
  self.grant = identity(subject)
 def run(self): return {}
def ask(question, subject, **kwargs):
 return Agent(question, subject, **kwargs).run()
''')
    python = root / '.venv/bin/python'
    python.parent.mkdir(parents=True)
    python.write_bytes(b'synthetic interpreter placeholder')
    return dict(backend_root=str(root), backend_src=str(src), python_executable=str(python),
                source_sha256={p.relative_to(src).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() for p in src.rglob('*.py')},
                expected_frame_line=52, output_directory=str(tmp_path / 'new-output'))


def ready():
    return dict(protocol=1, phase='bootstrap_ready', sandbox={k: True for k in ['no_new_privs', 'seccomp', 'capabilities_dropped', 'network_namespace_changed', 'backend_readonly']})


def rejected():
    return dict(protocol=1, phase='authentication_rejected', exception_type='QueryError',
                exception_module='wenshu.query.contracts', frame='wenshu/v2/context.py', line=52)


def test_prepare_does_not_spawn_or_copy_backend_source(tmp_path, monkeypatch):
    probe = implementation()
    data = job_data(tmp_path)
    monkeypatch.setattr(subprocess, 'Popen', lambda *a, **k: pytest.fail('prepare must never spawn'))
    result = probe.verify(data)
    assert result['status'] == 'prepared'
    assert result['backend_imported'] is False
    output = Path(data['output_directory'])
    assert set(p.name for p in output.iterdir()) == {'result.json'}
    assert not list(output.rglob('*.py'))
    with pytest.raises(FileExistsError):
        probe.verify(data)


@pytest.mark.parametrize('field', ['question', 'subject', 'command', 'environment', 'expected_exception_type', 'department_id'])
def test_job_rejects_runtime_or_business_overrides(tmp_path, field):
    probe = implementation()
    data = job_data(tmp_path)
    data[field] = 'user-controlled'
    with pytest.raises(ValueError):
        probe.ProbeJob.from_dict(data)


@pytest.mark.parametrize('bad', ['../secret.py', '/etc/secret.py', 'wenshu/.env', 'wenshu\\escape.py'])
def test_manifest_rejects_escape_and_non_source_paths(tmp_path, bad):
    probe = implementation()
    data = job_data(tmp_path)
    data['source_sha256'][bad] = 'a' * 64
    with pytest.raises(ValueError):
        probe.ProbeJob.from_dict(data)


def test_manifest_requires_complete_tree_and_matching_pins(tmp_path):
    probe = implementation()
    data = job_data(tmp_path)
    data['source_sha256'].pop('wenshu/__init__.py')
    with pytest.raises(ValueError, match='manifest'):
        probe.ProbeJob.from_dict(data)
    data = job_data(tmp_path / 'other')
    data['source_sha256']['wenshu/v2/agent.py'] = '0' * 64
    with pytest.raises(ValueError, match='SHA'):
        probe.ProbeJob.from_dict(data)


def test_job_rejects_output_inside_original_backend(tmp_path):
    probe = implementation()
    data = job_data(tmp_path)
    data['output_directory'] = str(Path(data['backend_root']) / 'probe-output')
    with pytest.raises(ValueError, match='output'):
        probe.ProbeJob.from_dict(data)


def test_expected_frame_must_be_actual_invalid_subject_raise(tmp_path):
    probe = implementation()
    data = job_data(tmp_path)
    data['expected_frame_line'] = 51
    with pytest.raises(ValueError, match='guard'):
        probe.ProbeJob.from_dict(data)


def test_bwrap_command_has_fixed_isolation_and_only_invalid_subject(tmp_path):
    probe = implementation()
    job = probe.ProbeJob.from_dict(job_data(tmp_path))
    command = probe.build_command(job, 19, host_net_inode=123)
    assert command[:3] == ['/usr/bin/setpriv', '--no-new-privs', '/usr/bin/bwrap']
    for option in ['--unshare-all', '--clearenv', '--die-with-parent', '--new-session']:
        assert option in command
    assert command[command.index('--cap-drop') + 1] == 'ALL'
    assert command[command.index('--ro-bind') + 1:command.index('--ro-bind') + 3] == ['/', '/']
    assert command[command.index('--seccomp') + 1] == '19'
    assert command[-4:-2] == ['-I', '-B']
    assert probe.INVALID_SUBJECT in command[-1]
    assert 'execute=False' in command[-1]
    compile(command[-1], '<sandbox-bootstrap>', 'exec')
    smoke = probe.build_command(job, 19, host_net_inode=123, smoke=True)
    assert smoke[-1] == '/bin/true'
    assert '-c' not in smoke


@pytest.mark.parametrize('change', ['wrong_line', 'wrong_module', 'wrong_frame', 'other_exception', 'no_ready', 'not_readonly', 'no_seccomp'])
def test_auth_pass_needs_exact_frame_and_bootstrap_evidence(tmp_path, change):
    probe = implementation()
    job = probe.ProbeJob.from_dict(job_data(tmp_path))
    before, after = ready(), rejected()
    if change == 'wrong_line': after['line'] = 51
    if change == 'wrong_module': after['exception_module'] = 'other'
    if change == 'wrong_frame': after['frame'] = 'other/context.py'
    if change == 'other_exception': after['exception_type'] = 'PermissionError'
    if change == 'not_readonly': before['sandbox']['backend_readonly'] = False
    if change == 'no_seccomp': before['sandbox']['seccomp'] = False
    rows = [after] if change == 'no_ready' else [before, after]
    result = probe.classify_protocol(job, 0, '\n'.join(map(json.dumps, rows)).encode())
    assert result['status'] != 'authentication_rejection_passed'


def test_auth_protocol_reports_attempts_as_unobserved(tmp_path):
    probe = implementation()
    job = probe.ProbeJob.from_dict(job_data(tmp_path))
    result = probe.classify_protocol(job, 0, '\n'.join(map(json.dumps, [ready(), rejected()])).encode())
    assert result['status'] == 'authentication_rejection_passed'
    assert result['network_attempts'] == 'unobserved'
    assert '0 attempts' not in json.dumps(result)
    assert probe.classify_protocol(job, -31, json.dumps(ready()).encode())['status'] == 'bootstrap_blocked'
    assert probe.classify_protocol(job, 1, b'')['status'] == 'sandbox_unavailable'


def test_network_filter_blocks_unix_socket_and_bypass_primitives():
    probe = implementation()
    required = {'socket', 'socketpair', 'connect', 'sendto', 'sendmsg', 'sendmmsg',
                'io_uring_setup', 'io_uring_enter', 'io_uring_register', 'setns', 'unshare',
                'mount', 'ptrace', 'process_vm_writev', 'pidfd_getfd', 'bpf'}
    assert required <= set(probe.DENIED_SYSCALLS)
    assert probe.FILTER_ACTION == 0x80000000  # KILL_PROCESS, never silently return EPERM.


def test_only_bpf_fd_is_inherited_and_closed_on_failure(tmp_path, monkeypatch):
    probe = implementation()
    data = job_data(tmp_path)
    owned = os.open(tmp_path / 'fake-bpf', os.O_CREAT | os.O_RDWR, 0o600)
    os.write(owned, b'BPF test')
    monkeypatch.setattr(probe, 'export_filter', lambda: owned)
    monkeypatch.setattr(probe, 'runtime_available', lambda: True)
    monkeypatch.setattr(probe, 'network_namespace_inode', lambda: 123)
    def fake_spawn(command, **kwargs):
        assert kwargs['close_fds'] is True
        assert kwargs['pass_fds'] == (owned,)
        assert kwargs['start_new_session'] is True
        assert kwargs['env'] == {}
        assert kwargs['stdin'] == subprocess.DEVNULL
        assert os.lseek(owned, 0, os.SEEK_CUR) == 0
        raise OSError('secret bootstrap message must not persist')
    monkeypatch.setattr(subprocess, 'Popen', fake_spawn)
    result = probe.verify(data, run=True)
    assert result['status'] == 'sandbox_unavailable'
    with pytest.raises(OSError): os.fstat(owned)
    saved = (Path(data['output_directory']) / 'result.json').read_text()
    assert 'secret bootstrap message' not in saved
    assert result['source_unchanged_after'] is True


def test_source_mutation_can_never_be_authentication_pass(tmp_path, monkeypatch):
    probe = implementation()
    data = job_data(tmp_path)
    owned = os.open(tmp_path / 'fake-bpf', os.O_CREAT | os.O_RDWR, 0o600)
    monkeypatch.setattr(probe, 'export_filter', lambda: owned)
    monkeypatch.setattr(probe, 'runtime_available', lambda: True)
    monkeypatch.setattr(probe, 'network_namespace_inode', lambda: 123)
    def fake_run(*args, **kwargs):
        (Path(data['backend_src']) / 'wenshu/v2/agent.py').write_text('# changed synthetic source')
        return 0, '\n'.join(map(json.dumps, [ready(), rejected()])).encode(), b''
    monkeypatch.setattr(probe, 'run_process', fake_run)
    result = probe.verify(data, run=True)
    assert result['status'] == 'source_changed'
    assert result['source_unchanged_after'] is False


def test_python_uses_fresh_cache_prefix_at_interpreter_start(tmp_path):
    probe = implementation()
    job = probe.ProbeJob.from_dict(job_data(tmp_path))
    command = probe.build_command(job, 19, host_net_inode=123)
    assert command[command.index('-X') + 1] == 'pycache_prefix=/tmp/wenshu-probe-pycache'
    assert '-B' in command and '-I' in command
    assert "'wenshu' in sys.modules" in command[-1]


def test_native_extension_cannot_replace_hashed_python_source(tmp_path):
    probe = implementation()
    data = job_data(tmp_path)
    (Path(data['backend_src']) / 'wenshu/v2/agent.so').write_bytes(b'unhashed extension')
    with pytest.raises(ValueError, match='extension'):
        probe.ProbeJob.from_dict(data)


def test_nested_directory_symlink_cannot_hide_unpinned_imports(tmp_path, monkeypatch):
    probe = implementation()
    data = job_data(tmp_path)
    directory = Path(data['backend_src']) / 'wenshu/plugin'
    directory.mkdir()
    # Simulate the symlink flag on Windows without creating a privileged junction.
    original = Path.is_symlink
    monkeypatch.setattr(Path, 'is_symlink', lambda path: path == directory or original(path))
    with pytest.raises(ValueError, match='symlink'):
        probe.ProbeJob.from_dict(data)


def fake_seccomp(monkeypatch, tmp_path, *, empty_export=False):
    probe = implementation()
    calls = []
    class Function:
        def __init__(self, name, action): self.name, self.action = name, action
        def __call__(self, *args):
            calls.append((self.name, args))
            return self.action(*args)
    def exported(context, fd):
        if not empty_export: os.write(fd, b'\x06\0\0\0\0\0\0\0')
        return 0
    library = SimpleNamespace(**{name: Function(name, action) for name, action in {
        'seccomp_init': lambda action: 123,
        'seccomp_release': lambda context: None,
        'seccomp_arch_native': lambda: 0xC000003E,
        'seccomp_arch_exist': lambda context, arch: -17,
        'seccomp_attr_set': lambda *args: 0,
        'seccomp_syscall_resolve_name': lambda name: 100 + probe.DENIED_SYSCALLS.index(name.decode()),
        'seccomp_rule_add': lambda *args: 0,
        'seccomp_export_bpf': exported,
    }.items()})
    created = []
    def memfd(name, flags):
        fd = os.open(tmp_path / 'anonymous-filter-fixture', os.O_CREAT | os.O_RDWR | os.O_TRUNC, 0o600)
        created.append(fd)
        return fd
    monkeypatch.setattr(probe, 'runtime_available', lambda: True)
    monkeypatch.setattr(probe.ctypes, 'CDLL', lambda path: library)
    monkeypatch.setattr(probe.os, 'memfd_create', memfd, raising=False)
    monkeypatch.setattr(probe.os, 'MFD_CLOEXEC', 1, raising=False)
    return probe, calls, created


def test_filter_export_does_not_load_host_filter_and_rewinds_fd(tmp_path, monkeypatch):
    probe, calls, created = fake_seccomp(monkeypatch, tmp_path)
    fd = probe.export_filter()
    try:
        assert os.read(fd, 8) == b'\x06\0\0\0\0\0\0\0'
        assert len([n for n, args in calls if n == 'seccomp_rule_add']) == len(probe.DENIED_SYSCALLS)
        assert all(args[1] == probe.FILTER_ACTION for n, args in calls if n == 'seccomp_rule_add')
        assert ('seccomp_attr_set', (123, 2, probe.FILTER_ACTION)) in calls
        assert not any(name == 'seccomp_load' for name, args in calls)
        assert calls[-1][0] == 'seccomp_release'
    finally:
        os.close(fd)


def test_failed_filter_export_closes_fd_and_releases_context(tmp_path, monkeypatch):
    probe, calls, created = fake_seccomp(monkeypatch, tmp_path, empty_export=True)
    with pytest.raises(OSError): probe.export_filter()
    with pytest.raises(OSError): os.fstat(created[0])
    assert calls[-1][0] == 'seccomp_release'


def test_timeout_kills_whole_process_group_without_retry(monkeypatch):
    probe = implementation()
    events = []
    class Process:
        pid = 1234
        def communicate(self, **kwargs):
            events.append(('communicate', kwargs))
            if len(events) == 1: raise subprocess.TimeoutExpired('fixed-command', 1)
            return b'', b''
    monkeypatch.setattr(subprocess, 'Popen', lambda *a, **k: Process())
    monkeypatch.setattr(probe.signal, 'SIGKILL', 9, raising=False)  # Linux-only runtime, simulated on Windows.
    monkeypatch.setattr(probe.os, 'killpg', lambda pid, sig: events.append(('killpg', pid, sig)), raising=False)
    with pytest.raises(subprocess.TimeoutExpired): probe.run_process(['fixed-command'], 19, 1)
    assert events[1] == ('killpg', 1234, probe.signal.SIGKILL)
    assert len(events) == 3


def test_unclassified_child_io_failure_does_not_claim_no_backend_import(tmp_path, monkeypatch):
    probe = implementation()
    data = job_data(tmp_path)
    owned = os.open(tmp_path / 'fake-bpf', os.O_CREAT | os.O_RDWR, 0o600)
    monkeypatch.setattr(probe, 'export_filter', lambda: owned)
    monkeypatch.setattr(probe, 'runtime_available', lambda: True)
    monkeypatch.setattr(probe, 'network_namespace_inode', lambda: 123)
    def failed_io(*args, **kwargs): raise OSError('child state uncertain')
    monkeypatch.setattr(probe, 'run_process', failed_io)
    result = probe.verify(data, run=True)
    assert result['backend_imported'] == 'not_established'


def test_cli_default_prepare_and_duplicate_job_rejection(tmp_path):
    data = job_data(tmp_path)
    job = tmp_path / 'job.json'
    job.write_text(json.dumps(data), encoding='utf-8')
    command = [__import__('sys').executable, 'scripts/verify_wenshu_isolated_contract.py', '--job', str(job)]
    completed = subprocess.run(command, capture_output=True, check=False)
    assert completed.returncode == 0
    assert json.loads(completed.stdout)['status'] == 'prepared'
    assert json.loads(completed.stdout)['backend_imported'] is False
    job.write_text('{"backend_root":"a","backend_root":"b"}')
    completed = subprocess.run(command, capture_output=True, check=False)
    assert completed.returncode == 2
    assert json.loads(completed.stdout)['status'] == 'invalid_job'


def change_context(data, source):
    path = Path(data['backend_src']) / 'wenshu/v2/context.py'
    path.write_text(source, encoding='utf-8')
    data['source_sha256']['wenshu/v2/context.py'] = hashlib.sha256(path.read_bytes()).hexdigest()


def test_configuration_dependent_guard_is_unknown_not_proven_rejection(tmp_path, monkeypatch):
    probe = implementation()
    data = job_data(tmp_path)
    change_context(data, '\n' * 47 + '''def identity(subject, department_id=None):
 admin=config()
 administrator=admin.get("enabled",False) and subject==admin.get("subject")
 if not administrator and (not subject.startswith("local-test:") or code not in companies()):
  raise QueryError("synthetic guard")
''')
    monkeypatch.setattr(subprocess, 'Popen', lambda *a, **k: pytest.fail('prepare must not spawn'))
    job = probe.ProbeJob.from_dict(data)
    assert job.static_guard_truth_unknown is True
    result = probe.verify(data)
    assert result['status'] == 'prepared'
    assert result['static_guard_truth_unknown'] is True


def test_constant_guard_is_explicitly_reported_proven(tmp_path):
    probe = implementation()
    job = probe.ProbeJob.from_dict(job_data(tmp_path))
    assert job.static_guard_truth_unknown is False


@pytest.mark.parametrize('condition', ['subject.startswith("local-test:")', 'False and not subject.startswith("local-test:")'])
def test_statically_false_invalid_identity_guard_remains_rejected(tmp_path, condition):
    probe = implementation()
    data = job_data(tmp_path)
    change_context(data, '\n' * 49 + 'def identity(subject, department_id=None):\n if ' + condition + ':\n  raise QueryError("synthetic")\n')
    with pytest.raises(ValueError, match='guard'):
        probe.ProbeJob.from_dict(data)


@pytest.mark.parametrize('source', [
    '\n' * 49 + 'def other(subject):\n if not subject.startswith("local-test:"):\n  raise QueryError("synthetic")\ndef identity(subject): return {}\n',
    '\n' * 49 + 'def identity(subject):\n if external_config():\n  raise QueryError("synthetic")\n',
])
def test_unknown_guard_cannot_accept_nonidentity_or_unrelated_raise(tmp_path, source):
    probe = implementation()
    data = job_data(tmp_path)
    change_context(data, source)
    with pytest.raises(ValueError, match='guard'):
        probe.ProbeJob.from_dict(data)
