"""Opt-in, fail-closed Linux sandbox for one fixed invalid-subject probe.

This never accepts a business question, valid identity, environment or command.
It exports libseccomp BPF; it never loads a filter into the calling process.
"""
import ast
import ctypes
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import platform
import re
import signal
import subprocess
import sys


INVALID_SUBJECT = 'invalid-prefix-negative-handshake'
FILTER_ACTION = 0x80000000  # SCMP_ACT_KILL_PROCESS
DENIED_SYSCALLS = (
    'socket', 'socketpair', 'connect', 'accept', 'accept4', 'bind', 'listen',
    'sendto', 'sendmsg', 'sendmmsg', 'recvfrom', 'recvmsg', 'recvmmsg',
    'io_uring_setup', 'io_uring_enter', 'io_uring_register',
    'setns', 'unshare', 'mount', 'umount2', 'pivot_root', 'chroot',
    'open_tree', 'move_mount', 'fsopen', 'fsconfig', 'fsmount', 'mount_setattr',
    'ptrace', 'process_vm_readv', 'process_vm_writev', 'pidfd_getfd', 'bpf',
)
SECCOMP_LIBRARY = '/lib/x86_64-linux-gnu/libseccomp.so.2'
EXPECTED_FRAME = 'wenshu/v2/context.py'
REQUIRED_MODULES = {'wenshu/v2/agent.py', EXPECTED_FRAME, 'wenshu/query/contracts.py'}
MAX_FILES, MAX_SOURCE_BYTES, MAX_TOTAL_BYTES = 256, 2 * 1024**2, 16 * 1024**2
SANDBOX_CHECKS = ('no_new_privs', 'seccomp', 'capabilities_dropped',
                  'network_namespace_changed', 'backend_readonly')


def _absolute(value, *, exists=True):
    if not isinstance(value, str) or not value or '\x00' in value:
        raise ValueError('absolute path required')
    path = Path(value)
    if not path.is_absolute() or (exists and not path.exists()):
        raise ValueError('existing absolute path required')
    return path.absolute()


def _source_files(src):
    package = src / 'wenshu'
    if not package.is_dir() or not package.resolve().is_relative_to(src.resolve()):
        raise ValueError('backend_src requires a contained wenshu package')
    if package.is_symlink() or any(p.is_symlink() for p in package.rglob('*')):
        raise ValueError('first-party symlink paths prohibited')
    if any(p.suffix in {'.so', '.pyd'} or (p.suffix == '.pyc' and '__pycache__' not in p.parts)
           for p in package.rglob('*')):
        raise ValueError('unhashed first-party extension or sourceless cache prohibited')
    files = sorted(package.rglob('*.py'))
    if not 1 <= len(files) <= MAX_FILES:
        raise ValueError('source manifest file budget exceeded')
    total = 0
    for path in files:
        if not path.resolve().is_relative_to(src.resolve()) or not path.is_file():
            raise ValueError('source manifest path escapes backend_src')
        size = path.stat().st_size
        total += size
        if size > MAX_SOURCE_BYTES or total > MAX_TOTAL_BYTES:
            raise ValueError('source manifest byte budget exceeded')
    return files


def _prefix_rejects(node):
    """Partial condition evaluation; unknown is never a proven rejection."""
    if isinstance(node, ast.Constant) and type(node.value) is bool:
        return node.value
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        value = _prefix_rejects(node.operand)
        return None if value is None else not value
    if isinstance(node, ast.BoolOp):
        values = [_prefix_rejects(v) for v in node.values]
        if isinstance(node.op, ast.Or):
            return True if True in values else (None if None in values else False)
        return False if False in values else (None if None in values else True)
    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name) and node.func.value.id == 'subject'
            and node.func.attr == 'startswith' and len(node.args) == 1
            and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str)):
        return INVALID_SUBJECT.startswith(node.args[0].value)
    return None


def _validate_guard(src, line):
    tree = ast.parse((src / EXPECTED_FRAME).read_bytes().decode('utf-8-sig'))
    identity = next((n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'identity'), None)
    if identity is None:
        raise ValueError('identity guard missing')
    for guard in identity.body:
        if not isinstance(guard, ast.If):
            continue
        truth = _prefix_rejects(guard.test)
        # Only a literal subject.startswith mismatch identifies this guard.
        # Config-dependent conjunctions remain unknown until the sandboxed test.
        mismatch = any(isinstance(n, ast.Call) and _prefix_rejects(n) is False
                       for n in ast.walk(guard.test))
        if truth is False or not mismatch:
            continue
        if any(isinstance(n, ast.Raise) and n.lineno == line
               and isinstance(n.exc, ast.Call) and isinstance(n.exc.func, ast.Name)
               and n.exc.func.id == 'QueryError' for n in guard.body):
            return truth is None
    raise ValueError('expected frame is not the invalid-subject guard')


@dataclass(frozen=True)
class ProbeJob:
    backend_root: Path
    python_executable: Path
    backend_src: Path
    source_sha256: dict
    output_directory: Path
    expected_frame_line: int
    timeout_seconds: float = 20
    static_guard_truth_unknown: bool = False

    @classmethod
    def from_dict(cls, data):
        required = {'backend_root', 'python_executable', 'backend_src', 'source_sha256',
                    'output_directory', 'expected_frame_line'}
        if not isinstance(data, dict) or set(data) - required - {'timeout_seconds'} or not required <= set(data):
            raise ValueError('invalid job fields; runtime/business overrides prohibited')
        root = _absolute(data['backend_root']).resolve()
        src = _absolute(data['backend_src']).resolve()
        python = _absolute(data['python_executable'])
        output = _absolute(data['output_directory'], exists=False)
        if not root.is_dir() or not src.is_dir() or not src.is_relative_to(root) or not python.is_file():
            raise ValueError('invalid backend paths')
        if output.resolve().is_relative_to(root) or root.is_relative_to(output.resolve()):
            raise ValueError('output must be separate from original backend')
        timeout = data.get('timeout_seconds', 20)
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 1 <= timeout <= 60:
            raise ValueError('timeout must be finite and within 1..60 seconds')
        line = data['expected_frame_line']
        if isinstance(line, bool) or not isinstance(line, int) or not 1 <= line <= 10000:
            raise ValueError('invalid guard line')
        pins = data['source_sha256']
        if not isinstance(pins, dict) or not REQUIRED_MODULES <= set(pins):
            raise ValueError('source manifest requires agent/context/contracts')
        for name, sha in pins.items():
            if (not isinstance(name, str) or '\\' in name or PurePosixPath(name).is_absolute()
                    or '..' in PurePosixPath(name).parts or not name.startswith('wenshu/')
                    or not name.endswith('.py') or not isinstance(sha, str)
                    or not re.fullmatch('[0-9a-f]{64}', sha)):
                raise ValueError('invalid source manifest')
        files = _source_files(src)
        if set(pins) != {p.relative_to(src).as_posix() for p in files}:
            raise ValueError('source manifest must cover the entire wenshu Python tree')
        if any(hashlib.sha256((src / name).read_bytes()).hexdigest() != sha for name, sha in pins.items()):
            raise ValueError('source SHA mismatch')
        guard_unknown = _validate_guard(src, line)
        return cls(root, python, src, dict(pins), output, line, timeout, guard_unknown)

    def unchanged(self):
        try:
            return (set(self.source_sha256) == {p.relative_to(self.backend_src).as_posix() for p in _source_files(self.backend_src)}
                    and all(hashlib.sha256((self.backend_src / n).read_bytes()).hexdigest() == s
                            for n, s in self.source_sha256.items()))
        except (OSError, ValueError):
            return False


def runtime_available():
    return (sys.platform == 'linux' and platform.machine() == 'x86_64'
            and hasattr(os, 'memfd_create') and Path(SECCOMP_LIBRARY).is_file()
            and all(os.access(p, os.X_OK) for p in ['/usr/bin/setpriv', '/usr/bin/bwrap', '/bin/true']))


def network_namespace_inode():
    return Path('/proc/self/ns/net').stat().st_ino


def export_filter():
    """libseccomp native ABI only, KILL bad ABI/syscalls, export to anonymous FD."""
    if not runtime_available():
        raise OSError('Linux x86_64 sandbox runtime unavailable')
    lib = ctypes.CDLL(SECCOMP_LIBRARY)
    signatures = {
        'seccomp_init': (ctypes.c_void_p, [ctypes.c_uint32]),
        'seccomp_release': (None, [ctypes.c_void_p]),
        'seccomp_arch_native': (ctypes.c_uint32, []),
        'seccomp_arch_exist': (ctypes.c_int, [ctypes.c_void_p, ctypes.c_uint32]),
        'seccomp_attr_set': (ctypes.c_int, [ctypes.c_void_p, ctypes.c_uint, ctypes.c_uint32]),
        'seccomp_syscall_resolve_name': (ctypes.c_int, [ctypes.c_char_p]),
        'seccomp_rule_add': (ctypes.c_int, [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int, ctypes.c_uint]),
        'seccomp_export_bpf': (ctypes.c_int, [ctypes.c_void_p, ctypes.c_int]),
    }
    for name, (result, args) in signatures.items():
        function = getattr(lib, name)
        function.restype, function.argtypes = result, args
    context = lib.seccomp_init(0x7FFF0000)  # ALLOW; no seccomp_load call exists.
    fd = None
    try:
        if not context or lib.seccomp_arch_native() != 0xC000003E:
            raise OSError('unsupported seccomp architecture')
        # Native x86_64 only; no x32 or i386 ABI permitted.
        if lib.seccomp_arch_exist(context, 0x4000003E) == 0 or lib.seccomp_arch_exist(context, 0x40000003) == 0:
            raise OSError('unexpected secondary seccomp architecture')
        if lib.seccomp_attr_set(context, 2, FILTER_ACTION) != 0:  # ACT_BADARCH
            raise OSError('cannot enforce bad-architecture action')
        for name in DENIED_SYSCALLS:
            number = lib.seccomp_syscall_resolve_name(name.encode('ascii'))
            if number < 0 or lib.seccomp_rule_add(context, FILTER_ACTION, number, 0) != 0:
                raise OSError('cannot enforce required syscall rule')
        fd = os.memfd_create('wenshu-negative-probe-bpf', os.MFD_CLOEXEC)
        if lib.seccomp_export_bpf(context, fd) != 0 or os.fstat(fd).st_size == 0:
            raise OSError('cannot export seccomp BPF')
        os.lseek(fd, 0, os.SEEK_SET)
        return fd
    except BaseException:
        if fd is not None:
            os.close(fd)
        raise
    finally:
        if context:
            lib.seccomp_release(context)


BOOTSTRAP = r'''
import contextlib, hashlib, io, json, pathlib, sys
C = CONFIGURATION
class Discard(io.TextIOBase):
 def write(self, value): return len(value)
def readonly(path):
 choices=[]
 for row in pathlib.Path('/proc/self/mountinfo').read_text().splitlines():
  fields=row.split();mount=fields[4].replace(chr(92)+'040',' ').replace(chr(92)+'011','\t').replace(chr(92)+'012','\n').replace(chr(92)+'134',chr(92))
  if str(path)==mount or str(path).startswith(mount.rstrip('/')+'/'):
   choices.append((len(mount),'ro' in fields[5].split(',')))
 return bool(choices) and max(choices)[1]
status={row.split(':',1)[0]:row.split(':',1)[1].strip() for row in pathlib.Path('/proc/self/status').read_text().splitlines() if ':' in row}
checks=dict(no_new_privs=status.get('NoNewPrivs')=='1', seccomp=status.get('Seccomp')=='2', capabilities_dropped=int(status.get('CapEff','1'),16)==0, network_namespace_changed=pathlib.Path('/proc/self/ns/net').stat().st_ino != C['host_net_inode'], backend_readonly=all(readonly(pathlib.Path(p)) for p in [C['root'],C['src'],C['python']]))
if not all(checks.values()):
 print(json.dumps(dict(protocol=1,phase='bootstrap_failed',sandbox=checks)),flush=True);sys.exit(3)
if sys.pycache_prefix!='/tmp/wenshu-probe-pycache' or not sys.dont_write_bytecode or 'wenshu' in sys.modules:
 print(json.dumps(dict(protocol=1,phase='bootstrap_failed')),flush=True);sys.exit(3)
if any(hashlib.sha256((pathlib.Path(C['src'])/name).read_bytes()).hexdigest()!=sha for name,sha in C['pins'].items()):
 print(json.dumps(dict(protocol=1,phase='source_changed')),flush=True);sys.exit(4)
print(json.dumps(dict(protocol=1,phase='bootstrap_ready',sandbox=checks)),flush=True)
phase='import'
try:
 with contextlib.redirect_stdout(Discard()),contextlib.redirect_stderr(Discard()):
  sys.path.insert(0,C['src'])
  from wenshu.v2.agent import ask
  from wenshu.query.contracts import QueryError
  phase='identity_negative_test'
  ask(question='bridge negative handshake; no enterprise sample',subject=INVALID_IDENTITY,execute=False,diagnostic=False,session_id=None,department_id=None,on_event=None,progress=None,background_followup=False)
 result=dict(protocol=1,phase='unexpected_return')
except Exception as error:
 leaf=error.__traceback__
 while leaf is not None and leaf.tb_next is not None:leaf=leaf.tb_next
 frame=pathlib.Path(leaf.tb_frame.f_code.co_filename).resolve() if leaf else None
 expected=pathlib.Path(C['src'])/'wenshu/v2/context.py'
 result=dict(protocol=1,phase='authentication_rejected' if phase=='identity_negative_test' and type(error).__name__=='QueryError' and type(error).__module__=='wenshu.query.contracts' and frame==expected and leaf.tb_lineno==C['line'] else 'bootstrap_or_backend_failed',exception_type=type(error).__name__,exception_module=type(error).__module__,frame='wenshu/v2/context.py' if frame==expected else '<other>',line=leaf.tb_lineno if leaf else None)
print(json.dumps(result,ensure_ascii=True),flush=True)
'''


def build_command(job, fd, *, host_net_inode, smoke=False):
    command = ['/usr/bin/setpriv', '--no-new-privs', '/usr/bin/bwrap',
               '--unshare-all', '--die-with-parent', '--new-session', '--cap-drop', 'ALL',
               '--clearenv', '--setenv', 'HOME', '/tmp', '--setenv', 'PATH', '/usr/bin:/bin',
               '--ro-bind', '/', '/', '--proc', '/proc', '--dev', '/dev',
               '--tmpfs', '/tmp', '--tmpfs', '/run', '--seccomp', str(fd),
               '--chdir', str(job.backend_root)]
    if smoke:
        return command + ['/bin/true']
    config = dict(root=str(job.backend_root), src=str(job.backend_src), python=str(job.python_executable),
                  pins=job.source_sha256, line=job.expected_frame_line, host_net_inode=host_net_inode)
    code = BOOTSTRAP.replace('CONFIGURATION', repr(config)).replace('INVALID_IDENTITY', repr(INVALID_SUBJECT))
    return command + [str(job.python_executable), '-X', 'pycache_prefix=/tmp/wenshu-probe-pycache', '-I', '-B', '-c', code]


def run_process(command, fd, timeout):
    process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               close_fds=True, pass_fds=(fd,), start_new_session=True, env={})
    try:
        out, err = process.communicate(timeout=timeout)
        return process.returncode, out, err
    except subprocess.TimeoutExpired:
        os.killpg(process.pid, signal.SIGKILL)
        process.communicate()
        raise


def classify_protocol(job, returncode, stdout):
    result = dict(status='sandbox_unavailable', network_attempts='unobserved')
    try:
        if len(stdout) > 16384:
            raise ValueError('oversized protocol')
        records = [json.loads(row) for row in stdout.decode('ascii').splitlines() if row.strip()]
        first = records[0]
        valid_ready = (first.get('protocol') == 1 and first.get('phase') == 'bootstrap_ready'
                       and set(first.get('sandbox', {})) == set(SANDBOX_CHECKS)
                       and all(first['sandbox'][key] is True for key in SANDBOX_CHECKS))
        if not valid_ready:
            return result
        result['status'] = 'bootstrap_blocked'
        if returncode or len(records) != 2:
            return result
        last = records[1]
        if (last.get('protocol') == 1 and last.get('phase') == 'authentication_rejected'
                and last.get('exception_type') == 'QueryError'
                and last.get('exception_module') == 'wenshu.query.contracts'
                and last.get('frame') == EXPECTED_FRAME and last.get('line') == job.expected_frame_line):
            result['status'] = 'authentication_rejection_passed'
        return result
    except (ValueError, UnicodeError, KeyError, IndexError, AttributeError, TypeError):
        return result


def verify(data, *, run=False, smoke=False):
    job = ProbeJob.from_dict(data)
    if type(run) is not bool or type(smoke) is not bool or (smoke and not run):
        raise ValueError('smoke requires explicit run')
    job.output_directory.mkdir(parents=True, exist_ok=False)
    result = dict(status='prepared', backend_imported=False, fixed_invalid_subject=True,
                  network_attempts='unobserved', source_unchanged_before=True,
                  static_guard_truth_unknown=job.static_guard_truth_unknown,
                  source_sha256=job.source_sha256, smoke=smoke)
    fd = None
    try:
        if run:
            if not runtime_available():
                result['status'] = 'sandbox_unavailable'
            else:
                fd = export_filter()
                os.lseek(fd, 0, os.SEEK_SET)
                command = build_command(job, fd, host_net_inode=network_namespace_inode(), smoke=smoke)
                if not smoke:
                    result['backend_imported'] = 'not_established'
                code, out, err = run_process(command, fd, job.timeout_seconds)
                result.update(returncode=code, stdout_bytes=len(out), stderr_bytes=len(err))
                if smoke:
                    result['status'] = 'sandbox_smoke_passed' if code == 0 else 'sandbox_unavailable'
                else:
                    result.update(classify_protocol(job, code, out))
                    result['backend_imported'] = 'not_established' if result['status'] != 'authentication_rejection_passed' else True
    except subprocess.TimeoutExpired:
        result['status'] = 'timeout'
        result['backend_imported'] = 'not_established'
    except (OSError, RuntimeError, AttributeError):
        result['status'] = 'sandbox_unavailable'
    finally:
        if fd is not None:
            os.close(fd)
        result['source_unchanged_after'] = job.unchanged()
        if not result['source_unchanged_after']:
            result['status'] = 'source_changed'
        (job.output_directory / 'result.json').write_text(json.dumps(result, indent=2), encoding='utf-8')
    return result
