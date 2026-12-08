"""Process bridge: stable per-user identity must be recognized by the backend."""
import json
from pathlib import Path
import subprocess

from bridge import Pilot
from result_status import BackendCallError
from multi_diagnostics import DiagnosticBackendError


class IndependentBackend:
    def __init__(self, root):
        self.pilot = Pilot(root)

    def health(self):
        return self.pilot.health()

    def authorize(self, grant):
        return self._call('authorize', {}, grant, lambda value: None, timeout=20)

    def diagnose(self, grant):
        return self._call('diagnose', {}, grant, lambda value: None, timeout=30)

    def call(self, operation, arguments, grant, emit):
        return self._call(operation, arguments, grant, emit)

    def _call(self, operation, arguments, grant, emit, timeout=None):
        command = [str(self.pilot.python), '-B', str(Path(__file__).with_name('multi_backend_child.py')),
                   str(self.pilot.root / 'src')]
        envelope = json.dumps({'operation': operation, 'arguments': arguments, 'grant': grant}) + '\n'
        if timeout:
            result = subprocess.run(command, input=envelope, capture_output=True, text=True,
                                    encoding='utf-8', cwd=self.pilot.root, timeout=timeout)
            lines, returncode = result.stdout.splitlines(), result.returncode
        else:
            with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, text=True, encoding='utf-8',
                                  cwd=self.pilot.root) as child:
                with child.stdin:
                    child.stdin.write(envelope)
                output = None
                failure = None
                callback_failure = None
                for line in child.stdout:
                    item = json.loads(line)
                    if 'event' in item:
                        if callback_failure is None:
                            try:
                                emit(item['event'])
                            except Exception as error:
                                # Drain the original child; do not let a revoked output block wait().
                                callback_failure = error
                    elif 'error' in item:
                        failure = item['error']
                    else:
                        output = item['result']
                code = child.wait()
                if callback_failure:
                    raise callback_failure
                if failure:
                    raise DiagnosticBackendError(failure['code'], failure)
                if code or output is None:
                    raise DiagnosticBackendError('backend_error', {'error_stage': 'bridge_exit'})
                return output
        output = None
        for line in lines:
            item = json.loads(line)
            if 'error' in item:
                raise DiagnosticBackendError(item['error']['code'], item['error'])
            if 'result' in item:
                output = item['result']
        if returncode or output is None:
            raise DiagnosticBackendError('backend_error', {'error_stage': 'bridge_exit'})
        return output
