"""The schema-only CLI does not print source SQL or claim a value result."""
import json
import hashlib
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from scripts.derive_reference_schema import main


def test_cli_returns_only_a_schema_pointer_and_no_result_authorization(tmp_path, capsys):
    record = {'file': str(tmp_path / 'schema.json'), 'sha256': 'a' * 64}
    with patch('scripts.derive_reference_schema.write_schema_evidence', return_value=record) as write:
        main(['--native-job', str(tmp_path / 'job.json'), '--output', record['file']])
    write.assert_called_once_with(Path(tmp_path / 'job.json'), Path(record['file']))
    output = json.loads(capsys.readouterr().out)
    assert output['reference_schema_evidence'] == record
    assert all(output[k] is False for k in ('values_available', 'execution_verified', 'comparison_authorized'))
    assert not {'rows', 'complete', 'truncated'} & output.keys()


@pytest.mark.parametrize('error', [ValueError('private SQL text'), FileExistsError('private path')])
def test_cli_failure_is_explicit_without_exposing_private_inputs(tmp_path, capsys, error):
    with patch('scripts.derive_reference_schema.write_schema_evidence', side_effect=error):
        with pytest.raises(SystemExit) as result:
            main(['--native-job', str(tmp_path / 'job.json'), '--output', str(tmp_path / 'schema.json')])
    captured = capsys.readouterr()
    assert result.value.code == 2
    assert 'private' not in captured.err and captured.out == ''
    assert type(error).__name__ in captured.err


def test_real_cli_proof_reaches_failed_reference_denominator_without_a_result(tmp_path, capsys, monkeypatch):
    from report_agent.evaluation.result_job import run_job

    insert = 'INSERT INTO tempdb..result(code,qty) SELECT code,qty FROM dbo.lines'
    source = ('DECLARE @sql nvarchar(max); CREATE TABLE tempdb..result(code varchar(50),qty int); '
              "SET @sql=N'" + insert + "'; EXEC(@sql); SELECT * FROM tempdb..result")
    cpt = tmp_path / 'reference.cpt'
    cpt.write_text('<WorkBook><TableDataMap><TableData name="ds"><Query><![CDATA[' + source +
                   ']]></Query></TableData></TableDataMap></WorkBook>', encoding='utf8')
    sha = lambda data: hashlib.sha256(data).hexdigest()
    captures = tmp_path / 'captures.json'
    captures.write_text(json.dumps([{'statement_sha256': sha(b'EXEC(@sql)'), 'text': insert,
                                     'text_sha256': sha(insert.encode())}]))
    native_job = tmp_path / 'native-job.json'
    native_job.write_text(json.dumps({'source_cpt': str(cpt), 'source_sha256': sha(cpt.read_bytes()),
        'dataset': 'ds', 'parameters': {}, 'snapshots': [{'table': 'lines'}],
        'object_bindings': {'dbo.lines': 'inputs.lines', 'tempdb..result': 'work.result'},
        'native_captures_file': str(captures), 'native_captures_sha256': sha(captures.read_bytes()),
        'clock_context': None}))
    main(['--native-job', str(native_job), '--output', str(tmp_path / 'proof.json')])
    record = json.loads(capsys.readouterr().out)['reference_schema_evidence']
    job = tmp_path / 'evaluate.json'
    job.write_text(json.dumps({'case_id': 'real-schema-integration', 'candidate_cpt': str(cpt),
        'reference_cpt': str(cpt), 'reference_sha256': sha(cpt.read_bytes()),
        'context': {'target_id': 'synthetic', 'data_version': 'v1', 'parameters': {}},
        'views': [{'id': 'detail', 'reference_dataset': 'ds'}], 'max_rows': 3,
        'executor_command': ['synthetic'], 'reference_schema_evidence': {'detail': record}}))
    def fail(command, **kwargs):
        raise subprocess.CalledProcessError(1, command)
    monkeypatch.setattr('report_agent.evaluation.result_job.subprocess.run', fail)
    result = run_job(job, tmp_path / 'evaluation', execute=True)
    assert result['failure_stage'] == 'reference_execution'
    assert result['field_score']['expected_fields'] == 2
    assert result['field_score']['evaluated_fields'] == 0
    assert result['field_score']['measurement_coverage'] == 0
    assert result['score'] is result['primary_score'] is None
    assert [field['name'] for field in result['field_metrics']['views'][0]['fields']] == ['code', 'qty']
    assert not (tmp_path / 'evaluation/reference-receipt.json').exists()
