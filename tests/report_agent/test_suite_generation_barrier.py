"""Legacy suites cannot interleave case generation with reference evaluation."""
import hashlib
import json
from pathlib import Path
import runpy
import subprocess
import sys

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / 'scripts/run_report_benchmark.py'


@pytest.mark.parametrize('flags', [[], ['--allow-model-input'], ['--execute', '--allow-model-input']])
def test_suite_generation_rejects_missing_gold_trap_before_open_or_launch(tmp_path, flags):
    trap = tmp_path / 'nonexistent-private-gold-suite.json'; output = tmp_path / 'out'
    proc = subprocess.run([sys.executable, str(SCRIPT), '--suite', str(trap), '--generate',
        '--output', str(output), *flags], capture_output=True, text=True)
    assert proc.returncode == 2
    assert 'run_parallel_catalog_benchmark.py' in proc.stderr
    assert 'Traceback' not in proc.stderr and 'FileNotFoundError' not in proc.stderr
    assert not output.exists() and not trap.exists()


def test_suite_generation_guard_precedes_every_reference_read_and_model_call(tmp_path, monkeypatch):
    import report_agent.evaluation.result_job as result_job
    def forbidden(*a, **kw): pytest.fail('No input read, generation or evaluator call is authorized here')
    monkeypatch.setattr(result_job, 'read', forbidden)
    monkeypatch.setattr(result_job, 'run_job', forbidden)
    monkeypatch.setattr(sys, 'argv', [str(SCRIPT), '--suite', str(tmp_path / 'gold-trap.json'),
        '--output', str(tmp_path / 'out'), '--generate', '--allow-model-input', '--execute'])
    with pytest.raises(SystemExit) as stopped: runpy.run_path(str(SCRIPT), run_name='__main__')
    assert stopped.value.code == 2
    assert not (tmp_path / 'out').exists()


def write_job(tmp_path, name, *, execute=False):
    raw = b'<WorkBook><TableDataMap><TableData name="d"><Query>SELECT 1 AS ID</Query></TableData></TableDataMap></WorkBook>'
    cpt = tmp_path / (name + '.cpt'); cpt.write_bytes(raw)
    context = {'target_id': 'synthetic-only', 'data_version': 'fixed', 'parameters': {}}
    packet = {'cpt_sha256': hashlib.sha256(raw).hexdigest(), 'context': context,
        'complete': True, 'truncated': False, 'views': {'d': {
            'columns': [{'name': 'ID', 'type': 'integer'}], 'rows': [[1]]}}}
    receipt = tmp_path / (name + '-rows.json'); receipt.write_text(json.dumps(packet))
    job = {'case_id': name, 'reference_cpt': str(cpt), 'candidate_cpt': str(cpt),
        'context': context, 'views': [{'id': 'd'}], 'max_rows': 10}
    if execute:
        broker = tmp_path / 'synthetic-broker.py'
        if not broker.exists():
            broker.write_text('''import json,sys
from pathlib import Path
request=json.loads(Path(sys.argv[-3]).read_text())
log=Path(__file__).with_name('broker-calls.jsonl')
with log.open('a') as f:f.write(json.dumps({'role':request['artifact_role'],'case':request.get('case_id')})+'\\n')
packet={'cpt_sha256':request['cpt_sha256'],'context':request['context'],'complete':True,'truncated':False,
'views':{'d':{'columns':[{'name':'ID','type':'integer'}],'rows':[[1]]}}}
Path(sys.argv[-1]).write_text(json.dumps(packet))
''')
        job['executor_command'] = [sys.executable, str(broker)]
    else:
        job.update(reference_results=str(receipt), candidate_results=str(receipt))
    path = tmp_path / (name + '-job.json'); path.write_text(json.dumps(job))
    return path


@pytest.mark.parametrize('execute', [False, True])
def test_imported_and_frozen_execution_suites_remain_supported(tmp_path, execute):
    jobs = [write_job(tmp_path, name, execute=execute) for name in ['first', 'second']]
    suite = tmp_path / 'suite.json'; suite.write_text(json.dumps([p.name for p in jobs]))
    command = [sys.executable, str(SCRIPT), '--suite', str(suite), '--output', str(tmp_path / 'out')]
    if execute: command.append('--execute')
    process = subprocess.run(command, capture_output=True, text=True)
    assert process.returncode == 0, process.stderr
    summary = json.loads((tmp_path / 'out/summary.json').read_text())
    assert summary['scheduled_cases'] == summary['scored_cases'] == 2
    assert summary['mean_primary_score'] == 100.0
    assert all(case['model_called'] is False for case in summary['cases'])
    assert all(case['executor_called'] is execute for case in summary['cases'])
    if execute:
        calls = [json.loads(line) for line in (tmp_path / 'broker-calls.jsonl').read_text().splitlines()]
        assert [c['role'] for c in calls] == ['reference', 'candidate', 'reference_after'] * 2


def test_single_case_generation_flags_remain_supported(tmp_path, monkeypatch):
    import report_agent.evaluation.result_job as result_job
    seen = []
    def evaluate(job, output, **options):
        seen.append((job, output, options))
        return {'state': 'passed', 'score': 100.0, 'primary_score': 100.0}
    monkeypatch.setattr(result_job, 'run_job', evaluate)
    job = tmp_path / 'source-only-job.json'; output = tmp_path / 'out'
    monkeypatch.setattr(sys, 'argv', [str(SCRIPT), '--job', str(job), '--output', str(output),
        '--generate', '--allow-model-input', '--execute'])
    runpy.run_path(str(SCRIPT), run_name='__main__')
    assert seen == [(job, output, {'execute': True, 'generate': True, 'allow_model_input': True})]
