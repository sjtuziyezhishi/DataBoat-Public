"""Explicit opt-in process bridge. No retries, SQL generation, or backend mutation."""
from dataclasses import dataclass
from contextlib import nullcontext
from copy import deepcopy
from pathlib import Path
import json
import math
import subprocess
import tempfile
import uuid
from integrations.feishu.identity import PilotGrant, scalar


class BridgeError(RuntimeError):
    pass


@dataclass(frozen=True)
class BridgeConfig:
    enabled: bool = False
    python_executable: str = ''
    backend_root: str = ''
    backend_src: str = ''
    timeout_seconds: float = 120
    business_definition_database: str = ''
    business_definition_context: dict | None = None

    def __post_init__(self):
        if type(self.enabled) is not bool:
            raise ValueError('enabled must be boolean')
        if isinstance(self.timeout_seconds, bool) or not isinstance(self.timeout_seconds, (int, float)) or not math.isfinite(self.timeout_seconds) or self.timeout_seconds <= 0:
            raise ValueError('positive finite timeout required')
        if bool(self.business_definition_database) != (self.business_definition_context is not None):
            raise ValueError('Business definitions require both a repository and an explicit context')
        if self.business_definition_database:
            from core.semantics.definitions import validate_definition_context
            database=Path(scalar(self.business_definition_database,'business_definition_database',4096))
            if not database.is_absolute() or not database.is_file():
                raise ValueError('Business definition repository requires an existing absolute file')
            object.__setattr__(self,'business_definition_context',
                deepcopy(validate_definition_context(self.business_definition_context)))
        if self.enabled:
            for name in ('python_executable', 'backend_root', 'backend_src'):
                value = scalar(getattr(self, name), name, 4096)
                if not Path(value).is_absolute() or not Path(value).exists():
                    raise ValueError(f'{name} requires an existing absolute path')


class BridgeClient:
    def __init__(self, *, mock=False, config=None):
        if type(mock) is not bool:
            raise ValueError('mock must be boolean')
        self.mock = mock
        self.config = config or BridgeConfig()

    def ask(self, question, grant, *, session_id=None):
        if not isinstance(question, str) or not question.strip() or len(question) > 32000 or '\x00' in question:
            raise ValueError('question must be a nonempty string up to 32000 characters')
        if not isinstance(grant, PilotGrant):
            raise PermissionError('server-resolved pilot grant required')
        grant.validate()
        if session_id is not None:
            scalar(session_id, 'session_id')
        if self.mock:
            return dict(mock=True, status='chat', answer='[MOCK：未调用模型或U9] ' + question, question=question, session_id=session_id or str(uuid.uuid4()), executed=False, result_released=False)
        if not self.config.enabled:
            raise BridgeError('real backend bridge is disabled')
        request = dict(question=question, subject=grant.subject, department_id=grant.department_id, session_id=session_id, expires_at=grant.expires_at.isoformat())
        worker = Path(__file__).with_name('worker.py').resolve()
        try:
            # This configuration comes from the server, never from the five-field chat IPC.
            temporary=(tempfile.TemporaryDirectory(prefix='databoat-native-')
                       if self.config.business_definition_database else nullcontext(None))
            with temporary as directory:
                command=[self.config.python_executable,str(worker),self.config.backend_src]
                if directory:
                    config_path=Path(directory)/'semantic-config.json'
                    config_path.write_text(json.dumps({'database':self.config.business_definition_database,
                        'context':self.config.business_definition_context}),encoding='utf8')
                    config_path.chmod(0o600)
                    command.append(str(config_path))
                completed = subprocess.run(command, input=json.dumps(request, ensure_ascii=True), cwd=self.config.backend_root, capture_output=True, text=True, encoding='utf-8', timeout=self.config.timeout_seconds, shell=False)
        except subprocess.TimeoutExpired as exc:
            raise BridgeError('backend timeout; request not replayed; backend effects may be incomplete') from exc
        except OSError as exc:
            raise BridgeError('backend process unavailable; request not replayed') from exc
        if completed.returncode:
            raise BridgeError('backend process failed; request not replayed')
        try:
            envelope = json.loads(completed.stdout)
            if envelope.get('ok') is not True or not isinstance(envelope.get('result'), dict):
                raise ValueError('invalid envelope')
            return envelope['result']
        except (ValueError, AttributeError) as exc:
            raise BridgeError('backend response invalid or failed; request not replayed') from exc
