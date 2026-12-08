"""Linux invocation-local process ownership, including detached descendants.

The helper is a subreaper before it launches the command. It owns no preexisting
process, never signals a process group, and exits only after reaping its tree.
"""
from __future__ import annotations

import argparse
import ctypes
import json
import math
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time


class ProcessOwnershipError(OSError):
    """Containment/cleanup could not be verified; callers must fail closed."""
    def __init__(self, message, *, supervisor_pid=None, supervisor_alive=False, status_file=None):
        super().__init__(message)
        self.supervisor_pid = supervisor_pid
        self.supervisor_alive = supervisor_alive
        self.status_file = str(status_file) if status_file else None
        self.cleanup_verified = False


def _status(path, value):
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(value, sort_keys=True), encoding='utf8')
    temporary.replace(path)


def _children():
    # Kernel-maintained direct children. The helper is single threaded and is
    # the sole reaper, so unreaped child PIDs cannot be recycled before a kill.
    path = Path('/proc/self/task') / str(os.getpid()) / 'children'
    return [int(pid) for pid in path.read_text().split()]


def _enable_ownership(owner_pid):
    if not sys.platform.startswith('linux'):
        raise OSError('Linux subreaper supervision is required')
    signal.signal(signal.SIGCHLD, signal.SIG_DFL)
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(36, 1, 0, 0, 0) != 0:  # PR_SET_CHILD_SUBREAPER
        raise OSError('Cannot enable invocation subreaper')
    active = ctypes.c_int()
    if libc.prctl(37, ctypes.byref(active), 0, 0, 0) != 0 or active.value != 1:
        raise OSError('Cannot verify invocation subreaper')
    if libc.prctl(1, signal.SIGTERM, 0, 0, 0) != 0:  # PR_SET_PDEATHSIG
        raise OSError('Cannot enable parent-death cleanup')
    if os.getppid() != owner_pid:
        raise OSError('Invocation owner exited before containment')
    _children()  # Require readable procfs before any command may launch.


def _helper(command, status_file, owner_pid):
    cancelled = False
    def cancel(signum, frame):
        nonlocal cancelled
        cancelled = True
    for signum in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(signum, cancel)
    try:
        _enable_ownership(owner_pid)
    except OSError:
        _status(status_file, {'state': 'ownership_unavailable', 'command_started': False,
                             'cleanup_verified': True, 'supervisor_pid': os.getpid()})
        return 125
    if cancelled:
        _status(status_file, {'state': 'cancelled_before_launch', 'command_started': False,
                             'cleanup_verified': True, 'supervisor_pid': os.getpid()})
        return 125
    try:
        command_process = subprocess.Popen(command, close_fds=True)
    except OSError as error:
        _status(status_file, {'state': 'launch_failed', 'error_type': type(error).__name__,
                             'command_started': False, 'cleanup_verified': True,
                             'supervisor_pid': os.getpid()})
        return 125
    try:
        _status(status_file, {'state': 'running', 'command_started': True,
                             'command_pid': command_process.pid, 'supervisor_pid': os.getpid(),
                             'cleanup_verified': False})
    except OSError:
        # A receipt-storage error must not abandon an already launched tree.
        cancelled = True
    while command_process.poll() is None and not cancelled:
        if os.getppid() != owner_pid: cancelled = True
        else: time.sleep(.01)
    command_code = command_process.returncode
    cleanup_started = time.monotonic()
    stalled_reported = False
    # Killing a parent promotes surviving descendants to this subreaper, even
    # after setsid/double-fork. Repeat until waitpid proves there are no children.
    wait_flags = os.WNOHANG | 0x40000000  # Linux __WALL includes clone children.
    while True:
        while True:
            try:
                pid, status = os.waitpid(-1, wait_flags)
            except ChildProcessError:
                pid = -1
            if pid <= 0: break
            if pid == command_process.pid:
                command_code = os.waitstatus_to_exitcode(status)
                command_process.returncode = command_code
        try:
            children = _children()
        except OSError:
            # Retain kernel adoption ownership while procfs is unavailable.
            time.sleep(.1)
            continue
        if pid == -1 and not children: break
        for child in children:
            # No other thread/handler reaps between listing and signalling.
            # Confirm wait ownership before signalling an unreaped child only.
            try:
                waited, status = os.waitpid(child, wait_flags)
                if waited:
                    if waited == command_process.pid:
                        command_code = os.waitstatus_to_exitcode(status)
                        command_process.returncode = command_code
                    continue
                os.kill(child, signal.SIGKILL)
            except (ChildProcessError, ProcessLookupError):
                continue
            except OSError:
                # Permission/namespace interference cannot become proof of
                # cleanup. Keep owning the tree and let the caller fail closed.
                continue
        if time.monotonic() - cleanup_started > 8 and not stalled_reported:
            try:
                _status(status_file, {'state': 'cleanup_stalled', 'command_started': True,
                    'command_pid': command_process.pid, 'supervisor_pid': os.getpid(),
                    'cleanup_verified': False})
            except OSError:
                pass
            stalled_reported = True
        # Never exit and abandon a live/unreaped child on a cleanup timeout.
        time.sleep(.1 if stalled_reported else .01)
    _status(status_file, {'state': 'cancelled' if cancelled else 'complete',
        'command_started': True, 'command_pid': command_process.pid,
        'supervisor_pid': os.getpid(), 'command_returncode': command_code,
        'cleanup_verified': True, 'cancelled': cancelled})
    return 0


def run_owned_process(argv, *, timeout, input=None, cwd=None, env=None,
                      stdout=None, stderr=None, text=False, encoding=None, errors=None,
                      cleanup_timeout=12):
    """subprocess.run-like results, with invocation-tree cleanup proof.

    Linux only. Unsupported containment fails before launching the command.
    An unverified supervisor remains alive owning its children; its PID/status
    are attached to ProcessOwnershipError and evaluation must remain blocked.
    """
    if not sys.platform.startswith('linux'):
        raise ProcessOwnershipError('Linux subreaper supervision is required')
    if type(timeout) not in (int, float) or not math.isfinite(timeout) or timeout <= 0:
        raise ValueError('Finite positive process timeout required')
    if type(cleanup_timeout) not in (int, float) or not math.isfinite(cleanup_timeout) or cleanup_timeout <= 0:
        raise ValueError('Finite positive cleanup timeout required')
    directory = Path(tempfile.mkdtemp(prefix='evoquery-owned-process-'))
    status_file = directory / 'status.json'
    process = None
    verified = False
    try:
        helper = [sys.executable, str(Path(__file__).resolve()), '--status', str(status_file),
                  '--owner-pid', str(os.getpid()), '--', *map(str, argv)]
        process = subprocess.Popen(helper, stdin=subprocess.PIPE if input is not None else subprocess.DEVNULL,
            stdout=stdout, stderr=stderr, cwd=cwd, env=env, text=text, encoding=encoding,
            errors=errors, start_new_session=True)
        timed_out = False; interrupted = None
        try:
            output, diagnostic = process.communicate(input, timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
        except BaseException as error:
            interrupted = error
        if timed_out or interrupted is not None:
            if process.poll() is None: process.send_signal(signal.SIGTERM)
            try:
                output, diagnostic = process.communicate(timeout=cleanup_timeout)
            except subprocess.TimeoutExpired:
                raise ProcessOwnershipError('Invocation cleanup is unverified',
                    supervisor_pid=process.pid, supervisor_alive=process.poll() is None,
                    status_file=status_file) from None
        try:
            status = json.loads(status_file.read_text(encoding='utf8'))
        except (OSError, ValueError):
            raise ProcessOwnershipError('Invocation ownership receipt is unavailable',
                supervisor_pid=process.pid, supervisor_alive=process.poll() is None,
                status_file=status_file) from None
        if status.get('supervisor_pid') != process.pid or status.get('cleanup_verified') is not True:
            raise ProcessOwnershipError('Invocation cleanup is unverified',
                supervisor_pid=process.pid, supervisor_alive=process.poll() is None,
                status_file=status_file)
        verified = True
        if not status.get('command_started'):
            if status.get('error_type') == 'FileNotFoundError':
                raise FileNotFoundError('Owned command executable was not found')
            raise ProcessOwnershipError('Invocation containment or command launch failed',
                                        supervisor_pid=process.pid)
        if interrupted is not None: raise interrupted
        if timed_out:
            # Match subprocess.run's timeout payload convention: captured bytes
            # remain available to the existing model usage/event parser.
            captured = output.encode(encoding or 'utf8', errors or 'strict') if isinstance(output, str) else output
            captured_err = diagnostic.encode(encoding or 'utf8', errors or 'strict') if isinstance(diagnostic, str) else diagnostic
            error = subprocess.TimeoutExpired(argv, timeout, output=captured, stderr=captured_err)
            error.supervisor_pid = process.pid
            error.command_pid = status.get('command_pid')
            error.cleanup_verified = True
            error.supervisor_alive = False
            raise error
        if status.get('cancelled'):
            raise ProcessOwnershipError('Invocation owner cancelled the command', supervisor_pid=process.pid)
        result = subprocess.CompletedProcess(argv, status['command_returncode'], output, diagnostic)
        result.supervisor_pid = process.pid
        result.command_pid = status['command_pid']
        result.cleanup_verified = True
        return result
    finally:
        if verified or process is None:
            shutil.rmtree(directory, ignore_errors=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--status', required=True, type=Path)
    parser.add_argument('--owner-pid', required=True, type=int)
    parser.add_argument('command', nargs=argparse.REMAINDER)
    args = parser.parse_args()
    command = args.command[1:] if args.command[:1] == ['--'] else args.command
    if not command: raise SystemExit(125)
    raise SystemExit(_helper(command, args.status, args.owner_pid))
