"""Optional per-process filesystem boundary for formal generation calls.

Operational isolation is hashed into generation controls and cannot change on
resume. No evaluator directories or database credential files are exposed.
"""
import hashlib
import os
from pathlib import Path


def generation_runtime_policy(environment=None):
    env = os.environ if environment is None else environment
    backend = env.get('EVOQUERY_GENERATION_ISOLATION_BACKEND', '')
    if not backend:
        return {'enabled': False}
    if backend not in {'bubblewrap', 'chroot'}:
        raise ValueError('Explicit supported generation filesystem isolation backend required')
    binary = Path(env.get('EVOQUERY_GENERATION_CODEX_BINARY', '')).resolve()
    if not binary.is_file():
        raise ValueError('Native generation executable required for isolated runtime')
    with binary.open('rb') as stream:
        if stream.read(4) != b'\x7fELF':
            raise ValueError('Native ELF generation executable required')
    return {'enabled': True, 'backend': backend, 'native_executable': str(binary),
            'native_executable_sha256': hashlib.sha256(binary.read_bytes()).hexdigest(),
            'evaluator_files_mounted': False, 'database_credentials_mounted': False}
