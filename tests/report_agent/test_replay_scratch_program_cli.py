import hashlib
import importlib.util
import json
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / 'scripts' / 'replay_scratch_program.py'
spec = importlib.util.spec_from_file_location('scratch_replay_cli', SCRIPT)
cli = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cli)


def fixture(tmp_path):
    identity = {'database': 'source', 'profile_id': 'synthetic', 'identity_mode': 'strict_reader'}
    files = {
        'source.cpt': b'<WorkBook><TableData name="ds"><Query>SELECT id FROM dbo.source</Query></TableData></WorkBook>',
        'snapshot.json': json.dumps({'source_id': 'synthetic', 'context': {'identity': identity}, 'complete': True,
            'truncated': False, 'exact_row_count': 1, 'columns': [{'name': 'id', 'sql_type': 'int', 'nullable': False}], 'rows': [[1]]}).encode(),
        'context.json': json.dumps({'state': 'measured', 'database_modified': False, 'identity': identity, 'context': {
            'database_collation': 'Chinese_PRC_CI_AS', 'tempdb_collation': 'Chinese_PRC_CI_AS', 'local_datetime': '2026-11-11T12:34:56.123',
            'date_first': 7, 'session_language': 'us_english'}}).encode(),
    }
    for name, raw in files.items(): (tmp_path / name).write_bytes(raw)
    sha = lambda name: hashlib.sha256(files[name]).hexdigest()
    job = {'source_cpt': 'source.cpt', 'source_sha256': sha('source.cpt'), 'dataset': 'ds', 'parameters': {},
        'snapshots': [{'file': 'snapshot.json', 'sha256': sha('snapshot.json'), 'table': 'source', 'max_rows': 2000}],
        'source_context_file': 'context.json', 'source_context_sha256': sha('context.json'), 'object_bindings': {'dbo.source': 'inputs.source'},
        'scratch_instance': {'host': '127.0.0.1', 'port': 15439, 'autostart': False, 'admin_credentials_file': 'not-read-offline.json'}, 'output': 'private-output'}
    path = tmp_path / 'job.json';path.write_text(json.dumps(job))
    return job, path


def test_offline_preflight_never_opens_credentials_or_creates_output(tmp_path, capsys):
    job, path = fixture(tmp_path)
    assert cli.main(['--job', str(path)]) == 0
    assert not (tmp_path / 'private-output').exists()
    assert json.loads(capsys.readouterr().out)['program_executed'] is False


@pytest.mark.parametrize('mutate', [
    lambda j: j.update(source_sha256='0' * 64),
    lambda j: j['snapshots'][0].update(max_rows=2001),
    lambda j: j['scratch_instance'].update(host='192.0.2.1'),
    lambda j: j['scratch_instance'].update(port=1433),
    lambda j: j['scratch_instance'].update(autostart=True),
    lambda j: j.update(dataset='missing'),
])
def test_invalid_job_fails_before_any_engine_connection(tmp_path, mutate):
    job, path = fixture(tmp_path);mutate(job)
    with pytest.raises(ValueError): cli.preflight(job, tmp_path)
    assert not (tmp_path / 'private-output').exists()


def test_symlink_snapshot_is_not_accepted_as_regular_pinned_input(tmp_path):
    job, _ = fixture(tmp_path)
    (tmp_path / 'link.json').symlink_to(tmp_path / 'snapshot.json')
    job['snapshots'][0]['file'] = 'link.json'
    with pytest.raises(ValueError, match='regular'): cli.preflight(job, tmp_path)


def test_typed_receipt_serialization_preserves_float_bytes_decimal():
    from decimal import Decimal
    value = cli._json_value([1.0000000000000002, b'A  ', Decimal('1.2300')])
    assert value == [{'physical_python_type': 'float', 'ieee_hex': '0x1.0000000000001p+0'},
                     {'physical_python_type': 'bytes', 'hex': '412020'}, {'physical_python_type': 'decimal', 'exact': '1.2300'}]
