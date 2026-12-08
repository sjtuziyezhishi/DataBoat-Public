import json

from report_agent.evaluation.result_job import digest, run_job


def test_primary_score_counts_correct_fields_instead_of_all_or_nothing(tmp_path):
    raw = '<WorkBook><TableDataMap><TableData name="d"><Query>SELECT 1 AS id</Query></TableData></TableDataMap></WorkBook>'
    for name in ['a', 'b']:(tmp_path/(name+'.cpt')).write_text(raw)
    context = {'target_id': 'fixture', 'data_version': 'v', 'parameters': {}}
    for name, value in [('a', '10.00'), ('b', '12.00')]:
        receipt = {'cpt_sha256': digest(tmp_path/(name+'.cpt')), 'context': context,
                   'complete': True, 'truncated': False, 'views': {'d': {
                       'columns': [{'name': 'id', 'type': 'integer'}, {'name': 'amount', 'type': 'decimal'}],
                       'rows': [[1, value]]}}}
        (tmp_path/(name+'.json')).write_text(json.dumps(receipt))
    job = {'case_id': 'fixture', 'candidate_cpt': 'b.cpt', 'reference_cpt': 'a.cpt',
           'candidate_results': 'b.json', 'reference_results': 'a.json',
           'context': context, 'views': [{'id': 'd'}], 'max_rows': 10}
    (tmp_path/'job.json').write_text(json.dumps(job))
    result = run_job(tmp_path/'job.json', tmp_path/'out')
    assert result['score'] == 0  # historical strict metric remains explicit
    assert result['primary_metric'] == 'value_overlap_accuracy'
    assert result['primary_score'] == 50
    assert result['field_score']['correct_fields'] == 1
    assert result['field_score']['expected_fields'] == 2
    assert result['field_score']['evaluated_fields'] == 2
    import subprocess, sys
    from pathlib import Path
    (tmp_path/'suite.json').write_text(json.dumps(['job.json']))
    script = Path(__file__).resolve().parents[2]/'scripts/run_report_benchmark.py'
    process = subprocess.run([sys.executable, str(script), '--suite', str(tmp_path/'suite.json'),
                              '--output', str(tmp_path/'suite-out')], capture_output=True)
    assert process.returncode == 1  # strict equivalence is still not a pass
    summary = json.loads((tmp_path/'suite-out/summary.json').read_text())
    assert summary['primary_metric'] == 'value_overlap_accuracy'
    assert summary['mean_primary_score'] == 50


def test_missing_reference_cannot_receive_a_fake_zero_primary_score(tmp_path):
    (tmp_path/'job.json').write_text(json.dumps({'case_id': 'fixture', 'candidate_cpt': 'missing', 'reference_cpt': 'missing'}))
    result = run_job(tmp_path/'job.json', tmp_path/'out')
    assert result['primary_score'] is None
    assert result['field_score']['expected_fields'] is None
