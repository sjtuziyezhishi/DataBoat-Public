"""Real Linux process trees; no model, database, service or global signals."""
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import time

import pytest

from report_agent.agents.owned_process import run_owned_process, ProcessOwnershipError
from report_agent.agents.codex_exec import SubprocessCommandRunner, CodexExecClient, CodexExecConfig
from report_agent.agents.base import RetryableGenerationError
from report_agent.evaluation.parallel_catalog import run_child, run_parallel
from report_agent.evaluation.result_job import read, write, digest

pytestmark = pytest.mark.skipif(not sys.platform.startswith('linux'), reason='Linux subreaper integration')


def _alive(pid):
    path = Path('/proc') / str(pid) / 'stat'
    try:
        return path.read_text().split(') ', 1)[1][0] != 'Z'
    except (FileNotFoundError, ProcessLookupError):
        return False


def _clean_own(pid):
    if _alive(pid): os.kill(pid, signal.SIGKILL)


def _program(pidfile, *, detached, hang):
    child = 'import os,time; from pathlib import Path; Path('+repr(str(pidfile)+'.tmp')+').write_text(str(os.getpid())); os.replace('+repr(str(pidfile)+'.tmp')+','+repr(str(pidfile))+'); time.sleep(30)'
    return ('import subprocess,sys,time; from pathlib import Path; '
            'subprocess.Popen([sys.executable,"-c",'+repr(child)+'],start_new_session='+str(detached)+'); '
            'deadline=time.monotonic()+5\n'
            'while not Path('+repr(str(pidfile))+').exists() and time.monotonic()<deadline: time.sleep(.005)\n'
            + ('time.sleep(30)\n' if hang else ''))


@pytest.mark.parametrize('detached', [False, True])
@pytest.mark.parametrize('hang', [False, True])
def test_normal_and_timeout_reap_all_descendants_including_new_sessions(tmp_path, detached, hang):
    pidfile = tmp_path / 'child.pid'
    try:
        if hang:
            with pytest.raises(subprocess.TimeoutExpired) as raised:
                run_owned_process([sys.executable, '-c', _program(pidfile, detached=detached, hang=True)],
                                  timeout=.5, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            assert raised.value.cleanup_verified is True
        else:
            result = run_owned_process([sys.executable, '-c', _program(pidfile, detached=detached, hang=False)],
                                       timeout=5, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            assert result.returncode == 0 and result.cleanup_verified is True
        child = int(pidfile.read_text())
        assert not (Path('/proc') / str(child)).exists()  # reaped, not just zombie
    finally:
        if pidfile.exists(): _clean_own(int(pidfile.read_text()))


def test_double_fork_fast_parent_exit_is_owned_without_pid_poll_tracking(tmp_path):
    pidfile = tmp_path / 'grandchild.pid'
    daemon = '''import os,time
from pathlib import Path
if os.fork(): os._exit(0)
os.setsid()
if os.fork(): os._exit(0)
Path('''+repr(str(pidfile)+'.tmp')+''').write_text(str(os.getpid()))
os.replace('''+repr(str(pidfile)+'.tmp')+''','''+repr(str(pidfile))+''')
time.sleep(30)
'''
    leader = ('import subprocess,sys,time; from pathlib import Path; subprocess.Popen([sys.executable,"-c",'+repr(daemon)+']); '
              'deadline=time.monotonic()+5\nwhile not Path('+repr(str(pidfile))+').exists() and time.monotonic()<deadline: time.sleep(.005)')
    try:
        result = run_owned_process([sys.executable, '-c', leader], timeout=5)
        assert result.cleanup_verified is True
        assert not (Path('/proc') / pidfile.read_text()).exists()
    finally:
        if pidfile.exists(): _clean_own(int(pidfile.read_text()))


def test_ownership_does_not_touch_unrelated_process(tmp_path):
    unrelated = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'], start_new_session=True)
    pidfile = tmp_path / 'child.pid'
    try:
        run_owned_process([sys.executable, '-c', _program(pidfile, detached=True, hang=False)], timeout=5)
        assert unrelated.poll() is None
    finally:
        unrelated.kill(); unrelated.wait(timeout=5)
        if pidfile.exists(): _clean_own(int(pidfile.read_text()))


def test_model_runner_preserves_text_io_nonzero_and_timeout_output(tmp_path):
    runner = SubprocessCommandRunner()
    result = runner.run([sys.executable, '-c', 'import sys; print(sys.stdin.read()); print("diagnostic",file=sys.stderr); sys.exit(7)'],
        input_text='synthetic input', cwd=tmp_path, env={'PATH': '/usr/bin:/bin'}, timeout_seconds=5)
    assert result.returncode == 7
    assert result.stdout.strip() == 'synthetic input'
    assert result.stderr.strip() == 'diagnostic'
    pidfile = tmp_path / 'child.pid'
    program = 'print("partial-output",flush=True); '+_program(pidfile, detached=True, hang=True)
    try:
        with pytest.raises(subprocess.TimeoutExpired) as raised:
            runner.run([sys.executable, '-c', program], input_text='', cwd=tmp_path,
                       env={'PATH': '/usr/bin:/bin'}, timeout_seconds=.5)
        assert b'partial-output' in raised.value.output
        assert raised.value.cleanup_verified is True
        assert not _alive(int(pidfile.read_text()))
    finally:
        if pidfile.exists(): _clean_own(int(pidfile.read_text()))


def test_actual_codex_adapter_timeout_preserves_partial_usage_without_model(tmp_path):
    script = tmp_path / 'synthetic-cli'
    script.write_text('#!'+sys.executable+'\nimport sys,time,json\nsys.stdin.read()\nprint(json.dumps({"type":"turn.completed","usage":{"input_tokens":2,"output_tokens":3}}),flush=True)\ntime.sleep(30)\n')
    script.chmod(0o700)
    client = CodexExecClient(CodexExecConfig(workspace=tmp_path, codex_home=tmp_path / 'home',
        executable=str(script), model='synthetic', timeout_seconds=.5))
    with pytest.raises(RetryableGenerationError) as raised:
        client.invoke('worker', 'Synthetic only', {}, {'type': 'object'})
    assert raised.value.usage.total_tokens == 5


def test_case_normal_return_is_terminal_only_after_detached_cleanup(tmp_path):
    pidfile = tmp_path / 'child.pid'
    try:
        receipt = run_child([sys.executable, '-c', _program(pidfile, detached=True, hang=False)], tmp_path / 'log', 5)
        assert receipt['state'] == 'complete'
        assert receipt['cleanup_verified'] is True and receipt['alive'] is False
        assert not (Path('/proc') / pidfile.read_text()).exists()
    finally:
        if pidfile.exists(): _clean_own(int(pidfile.read_text()))


def test_lost_supervisor_receipt_fails_closed_with_no_false_terminal_proof(tmp_path):
    pidfile = tmp_path / 'child.pid'; error = None
    program = ('import os,signal,time; from pathlib import Path; Path('+repr(str(pidfile))+').write_text(str(os.getpid())); '
               'os.kill(os.getppid(),signal.SIGKILL); time.sleep(30)')
    try:
        with pytest.raises(ProcessOwnershipError) as raised:
            run_owned_process([sys.executable, '-c', program], timeout=.3, cleanup_timeout=.3,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        error = raised.value
        assert error.cleanup_verified is False
    finally:
        if pidfile.exists(): _clean_own(int(pidfile.read_text()))
        if error and error.status_file: shutil.rmtree(Path(error.status_file).parent, ignore_errors=True)


def test_unverified_generation_cleanup_keeps_global_evaluation_barrier_closed(tmp_path):
    source = tmp_path / 'source.cpt'; source.write_text('<WorkBook/>')
    write(tmp_path / 'transport.json', {}); write(tmp_path / 'eval.json', {})
    path = tmp_path / 'job.json'
    write(path, {'output': str(tmp_path / 'run'), 'transport_config': 'transport.json', 'max_workers': 1,
        'runtime': {}, 'cases': [{'case_id': 'case', 'name': 'synthetic', 'source_cpt': 'source.cpt',
                                 'source_sha256': digest(source), 'evaluation_job': 'eval.json'}]})
    phases = []
    def runner(command, log, timeout):
        phases.append(command[-1])
        return {'state': 'complete', 'returncode': 0, 'alive': False, 'cleanup_verified': False}
    with pytest.raises(RuntimeError, match='cleanup unverified'):
        run_parallel(path, runner=runner)
    assert phases == ['generate']


def test_owner_death_requests_cleanup_of_owned_command(tmp_path):
    pidfile = tmp_path / 'owned.pid'
    command = 'import os,time; from pathlib import Path; Path('+repr(str(pidfile)+'.tmp')+').write_text(str(os.getpid())); os.replace('+repr(str(pidfile)+'.tmp')+','+repr(str(pidfile))+'); time.sleep(30)'
    root = Path(__file__).resolve().parents[2]
    program = ('import sys; sys.path.insert(0,'+repr(str(root))+'); '
               'from report_agent.agents.owned_process import run_owned_process; '
               'run_owned_process([sys.executable,"-c",'+repr(command)+'],timeout=30)')
    parent = subprocess.Popen([sys.executable, '-c', program], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    helper = None; status_file = None
    try:
        deadline = time.monotonic() + 5
        while not pidfile.exists() and time.monotonic() < deadline: time.sleep(.01)
        assert pidfile.exists()
        helpers = (Path('/proc') / str(parent.pid) / 'task' / str(parent.pid) / 'children').read_text().split()
        assert len(helpers) == 1
        helper = int(helpers[0])
        argv = (Path('/proc') / str(helper) / 'cmdline').read_bytes().split(b'\0')
        status_file = Path(os.fsdecode(argv[argv.index(b'--status') + 1]))
        parent.kill(); parent.wait(timeout=5)
        while _alive(int(pidfile.read_text())) and time.monotonic() < deadline: time.sleep(.01)
        assert not _alive(int(pidfile.read_text()))
        while (not status_file.exists() or read(status_file).get('cleanup_verified') is not True) and time.monotonic() < deadline:
            time.sleep(.01)
        assert read(status_file)['cleanup_verified'] is True
    finally:
        if parent.poll() is None: parent.kill(); parent.wait(timeout=5)
        if pidfile.exists(): _clean_own(int(pidfile.read_text()))
        if helper: _clean_own(helper)
        if status_file: shutil.rmtree(status_file.parent, ignore_errors=True)


def test_codex_ownership_failure_is_deterministic_and_redacted(tmp_path):
    from report_agent.agents.base import DeterministicHardFailure
    class Unverified:
        def run(self, *args, **kwargs): raise ProcessOwnershipError('SECRET lifecycle diagnostic')
    client = CodexExecClient(CodexExecConfig(workspace=tmp_path, codex_home=tmp_path / 'home'), runner=Unverified())
    with pytest.raises(DeterministicHardFailure, match='ownership or cleanup') as raised:
        client.invoke('worker', 'Synthetic only', {}, {'type': 'object'})
    assert 'SECRET' not in str(raised.value)


def test_alive_treats_disappeared_procfs_process_as_terminal(monkeypatch):
    # Linux can return ESRCH after /proc/<pid>/stat is opened but before read.
    # This is process disappearance, not evidence that an owned child survived.
    def disappeared(self, *args, **kwargs):
        raise ProcessLookupError(3, 'No such process')
    monkeypatch.setattr(Path, 'read_text', disappeared)
    assert _alive(12345) is False
