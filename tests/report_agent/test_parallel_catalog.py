import threading
import time
import sys
import os
from pathlib import Path

import pytest

from report_agent.evaluation.parallel_catalog import run_parallel, run_child
from report_agent.evaluation.result_job import read, write, digest


def manifest(tmp_path):
    source = tmp_path/'source.cpt'; source.write_text('<WorkBook/>')
    write(tmp_path/'transport.json', {})
    write(tmp_path/'eval.json', {})
    job = {'output': str(tmp_path/'run'), 'transport_config': 'transport.json',
           'max_workers': 2, 'case_timeout_seconds': 10, 'runtime': {'timeout_seconds': 5},
           'cases': [{'case_id': 'c'+str(i), 'name': 'case', 'source_cpt': 'source.cpt',
                      'source_sha256': digest(source), 'evaluation_job': 'eval.json'} for i in range(4)]}
    path = tmp_path/'manifest.json'; write(path, job)
    return path, job


def test_concurrency_barrier_failures_and_unknown_scores(tmp_path):
    path, job = manifest(tmp_path)
    lock = threading.Lock(); active = 0; peak = 0; generated = []
    def runner(command, log, timeout):
        nonlocal active, peak
        child = read(command[command.index('--job')+1]); phase = command[-1]
        case = child['cases'][0]['case_id']; output = Path(child['output'])
        with lock:
            active += 1; peak = max(peak, active)
            if phase == 'evaluate': assert len(generated) == 4
        time.sleep(.025)
        if phase == 'generate':
            output.mkdir(); generated.append(case)
            write(output/'progress.json', {'generation_complete': True, 'cases': [{'case_id': case, 'generation_state': 'complete'}]})
        else:
            write(output/'progress.json', {'generation_complete': True, 'cases': [{'case_id': case, 'generation_state': 'complete', 'field_accuracy': .5, 'field_score': {'correct_fields': 1, 'expected_fields': 2}}]})
        with lock: active -= 1
        return {'state': 'failed' if case == 'c1' and phase == 'generate' else 'complete', 'returncode': 1 if case == 'c1' else 0}
    result = run_parallel(path, runner=runner)
    assert peak == 2
    assert result['cases'][1]['primary_score'] is None
    assert result['mean_primary_score'] is None
    assert result['correct_fields'] is None
    assert result['cases'][0]['reference_fields'] == 2
    assert result['cases'][0]['correct_fields'] == 1
    assert len({r['output'] for r in result['cases']}) == 4
    with pytest.raises(FileExistsError): run_parallel(path, runner=runner)


@pytest.mark.parametrize('mutation', ['duplicate', 'hash', 'workers', 'missing',
                                      'missing_evaluation_key', 'missing_source_key'])
def test_invalid_manifest_dispatches_nothing(tmp_path, mutation):
    path, job = manifest(tmp_path)
    if mutation == 'duplicate': job['cases'][1]['case_id'] = 'c0'
    if mutation == 'hash': job['cases'][-1]['source_sha256'] = '0'*64
    if mutation == 'workers': job['max_workers'] = 4
    if mutation == 'missing': job['cases'][-1]['evaluation_job'] = 'absent.json'
    if mutation == 'missing_evaluation_key': del job['cases'][-1]['evaluation_job']
    if mutation == 'missing_source_key': del job['cases'][-1]['source_cpt']
    write(path, job)
    with pytest.raises((ValueError, FileNotFoundError)):
        run_parallel(path, runner=lambda *a: pytest.fail('must validate before dispatch'))
    assert not Path(job['output']).exists()


def test_unsupported_platform_rejects_before_launch_and_never_certifies_cleanup(tmp_path, monkeypatch):
    from report_agent.agents import owned_process
    monkeypatch.setattr(owned_process.sys, 'platform', 'win32')
    monkeypatch.setattr(owned_process.subprocess, 'Popen',
        lambda *a, **k: pytest.fail('Unsupported platform must not launch a process'))
    log = tmp_path/'unsupported.log'
    receipt = run_child([sys.executable, '-c', 'print("never")'], log, 5)
    assert receipt['state'] == 'termination_failed'
    assert receipt['cleanup_verified'] is False
    assert receipt['pid'] is None and receipt['ownership'] == 'unverified'
    assert log.read_bytes() == b''


@pytest.mark.skipif(not sys.platform.startswith('linux'), reason='Linux invocation subreaper integration')
def test_real_subprocess_exit_and_timeout_are_terminal(tmp_path):
    success = run_child([sys.executable, '-c', 'print("synthetic child")'], tmp_path/'ok.log', 10)
    assert success['state'] == 'complete' and success['returncode'] == 0
    assert success['alive'] is False
    failure = run_child([sys.executable, '-c', 'raise SystemExit(7)'], tmp_path/'failed.log', 10)
    assert failure['state'] == 'failed' and failure['returncode'] == 7
    timeout = run_child([sys.executable, '-c', 'import time; time.sleep(20)'], tmp_path/'timeout.log', .1)
    assert timeout['state'] == 'timed_out' and timeout['alive'] is False
    with pytest.raises(FileExistsError):
        run_child([sys.executable, '-c', 'print("never")'], tmp_path/'ok.log', 10)


@pytest.mark.skipif(not sys.platform.startswith('linux'), reason='Linux invocation subreaper integration')
def test_timeout_terminates_descendant_process(tmp_path):
    log = tmp_path/'tree.log'
    program = ('import subprocess,sys,time; '
               'child=subprocess.Popen([sys.executable,"-c","import time; time.sleep(30)"]); '
               'print(child.pid,flush=True); time.sleep(30)')
    receipt = run_child([sys.executable, '-c', program], log, 2)
    assert receipt['state'] == 'timed_out' and receipt['alive'] is False
    descendant = int(log.read_text().strip())
    if os.name == 'nt':
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel.OpenProcess(0x100000, False, descendant)
        if handle:
            try: assert kernel.WaitForSingleObject(handle, 0) == 0
            finally: kernel.CloseHandle(handle)
    else:
        # A killed orphan may remain a zombie until init reaps it.
        stat = Path('/proc')/str(descendant)/'stat'
        if stat.exists():
            assert stat.read_text().split(') ', 1)[1].startswith('Z ')
        else:
            with pytest.raises(ProcessLookupError): os.kill(descendant, 0)
