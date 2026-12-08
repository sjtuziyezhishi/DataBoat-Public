import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone
import pytest

from integrations.feishu.identity import Identity, PilotMapping, IdentityResolver
from integrations.wenshu_bridge import BridgeClient, BridgeConfig, BridgeError


def resolver():
    identity = Identity('tenant', 'app', 'user')
    mapping = PilotMapping(identity, 'pilot', datetime.now(timezone.utc) + timedelta(hours=1))
    return identity, IdentityResolver([mapping])


def test_mapping_approved_exact_and_expires():
    identity, lookup = resolver()
    grant = lookup.resolve(identity)
    assert grant.subject.startswith('local-test:DEMO01:feishu:')
    assert grant.department_id == 'pilot'
    with pytest.raises(PermissionError):
        lookup.resolve(Identity('tenant', 'app', 'ADMIN'))
    with pytest.raises(PermissionError):
        IdentityResolver([PilotMapping(identity, 'pilot', datetime.now(timezone.utc) - timedelta(seconds=1))]).resolve(identity)
    with pytest.raises(ValueError):
        PilotMapping(identity, 'ADMIN', datetime.now(timezone.utc))


def test_identity_separation_and_validation():
    identity, lookup = resolver()
    other = Identity('tenant', 'app', 'user2')
    lookup2 = IdentityResolver([PilotMapping(other, 'comparison', datetime.now(timezone.utc) + timedelta(hours=1))])
    assert lookup.resolve(identity).subject != lookup2.resolve(other).subject
    with pytest.raises(ValueError):
        Identity({}, 'app', 'user')
    with pytest.raises(TypeError):
        Identity('tenant', 'app', 'user', role='admin')


def test_mock_session_and_unmodified_question():
    identity, lookup = resolver()
    client = BridgeClient(mock=True)
    first = client.ask('  那同比呢？  ', lookup.resolve(identity))
    second = client.ask('追问', lookup.resolve(identity), session_id=first['session_id'])
    assert first['mock'] is True
    assert first['question'] == '  那同比呢？  '
    assert second['session_id'] == first['session_id']
    for bad in [None, {}, True, '', ' ']:
        with pytest.raises(ValueError):
            client.ask(bad, lookup.resolve(identity))
    with pytest.raises(ValueError):
        client.ask('ok', lookup.resolve(identity), session_id={})


def test_real_default_disabled():
    identity, lookup = resolver()
    with pytest.raises(BridgeError, match='disabled'):
        BridgeClient().ask('问题', lookup.resolve(identity))


def test_mock_cli():
    result = subprocess.run([sys.executable, '-m', 'apps.data_qa', '--mock', '--question', '测试'], capture_output=True, text=True, encoding='utf-8')
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)['mock'] is True


def test_external_worker_contract(tmp_path):
    package = tmp_path / 'src' / 'wenshu' / 'v2'
    package.mkdir(parents=True)
    (package.parent / '__init__.py').write_text('')
    (package / '__init__.py').write_text('')
    (package / 'agent.py').write_text('''from decimal import Decimal
from pathlib import Path
def ask(**kwargs):
    print('backend chatter')
    assert kwargs['execute'] is True
    assert kwargs['diagnostic'] is False
    assert kwargs['background_followup'] is False
    return dict(status='partial', session_id=kwargs['session_id'] or 'backend-session', answer='原样', amount=Decimal('1.20'), path=Path('artifact'))
''', encoding='utf-8')
    identity, lookup = resolver()
    client = BridgeClient(config=BridgeConfig(enabled=True, python_executable=sys.executable, backend_root=str(tmp_path), backend_src=str(tmp_path / 'src')))
    result = client.ask('原话', lookup.resolve(identity), session_id='owned-session')
    assert result['session_id'] == 'owned-session'
    assert result['status'] == 'partial'
    assert result['amount'] == '1.20'
    assert result['path'] == 'artifact'


def test_timeout_no_replay(tmp_path):
    package = tmp_path / 'src' / 'wenshu' / 'v2'
    package.mkdir(parents=True)
    (package.parent / '__init__.py').write_text('')
    (package / '__init__.py').write_text('')
    (package / 'agent.py').write_text('import time\ndef ask(**kwargs):\n time.sleep(10)\n')
    identity, lookup = resolver()
    client = BridgeClient(config=BridgeConfig(enabled=True, python_executable=sys.executable, backend_root=str(tmp_path), backend_src=str(tmp_path / 'src'), timeout_seconds=0.1))
    with pytest.raises(BridgeError, match='timeout.*not replayed'):
        client.ask('问题', lookup.resolve(identity))

def test_config_and_grant_reject_escalation():
    from integrations.feishu.identity import PilotGrant
    expiry = datetime.now(timezone.utc) + timedelta(hours=1)
    with pytest.raises(PermissionError):
        BridgeClient(mock=True).ask('hi', PilotGrant('local-test:ADMIN', 'pilot', expiry))
    for timeout in [True, float('nan'), -1, 0]:
        with pytest.raises(ValueError):
            BridgeConfig(timeout_seconds=timeout)
    with pytest.raises(ValueError):
        BridgeConfig(enabled=True)


def test_worker_safe_serializer():
    from integrations.wenshu_bridge.worker import safe
    from decimal import Decimal
    from dataclasses import dataclass
    @dataclass
    class Record:
        amount: Decimal
    assert safe(Record(Decimal('2.00'))) == {'amount': '2.00'}
    class Secret:
        def __repr__(self):
            raise AssertionError('must not print arbitrary object')
    assert safe(Secret()) == {'unsupported_type': 'Secret'}
    cycle = []
    cycle.append(cycle)
    with pytest.raises(ValueError):
        safe(cycle)

def test_subprocess_request_is_ascii_json(monkeypatch, tmp_path):
    # Cross-platform stdin decoding must not depend on backend Python locale.
    import subprocess
    def run(command, **kwargs):
        assert kwargs['input'].isascii()
        assert json.loads(kwargs['input'])['question'] == '原话'
        return subprocess.CompletedProcess(command, 0, '{"ok": true, "result": {"session_id": "s"}}', '')
    monkeypatch.setattr(subprocess, 'run', run)
    identity, lookup = resolver()
    config = BridgeConfig(enabled=True, python_executable=sys.executable, backend_root=str(tmp_path), backend_src=str(tmp_path))
    assert BridgeClient(config=config).ask('原话', lookup.resolve(identity))['session_id'] == 's'

def test_external_worker_max_chinese_question(tmp_path):
    package = tmp_path / 'src' / 'wenshu' / 'v2'
    package.mkdir(parents=True)
    (package.parent / '__init__.py').write_text('')
    (package / '__init__.py').write_text('')
    (package / 'agent.py').write_text('def ask(**kwargs):\n return dict(question=kwargs["question"], session_id="boundary")\n')
    identity, lookup = resolver()
    client = BridgeClient(config=BridgeConfig(enabled=True, python_executable=sys.executable, backend_root=str(tmp_path), backend_src=str(tmp_path / 'src')))
    question = '\u4e2d' * 32000
    assert client.ask(question, lookup.resolve(identity))['question'] == question


def test_worker_rejects_oversized_ipc():
    from pathlib import Path
    from integrations.wenshu_bridge import worker
    result = subprocess.run([sys.executable, str(Path(worker.__file__)), '.'], input=' ' * (1024 * 1024 + 1), text=True, capture_output=True)
    assert json.loads(result.stdout)['ok'] is False
