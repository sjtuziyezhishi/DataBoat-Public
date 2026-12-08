"""The ordinary new-suite entry must use the repaired numeric adapter too."""
from core.experiments import semantic_suite
from tests.databoat.test_semantic_experiment_runner import Models, job_file


def test_new_suite_executes_real_decimal_cast_plan_and_freezes_adapter_version(tmp_path):
    job = job_file(tmp_path)
    manifest = semantic_suite.prepare_suite(job)
    base = Models()

    def factory(case_id, arm, output):
        original = base(case_id, arm, output)

        class Client:
            def invoke(self, *args):
                result = original.invoke(*args)
                if case_id == 'amount_units':
                    result.data['projections'][1]['expression'] = 'CAST(o.A1 AS DECIMAL(28,0)) * 10000'
                return result

        return Client()

    result = semantic_suite.run_suite(job, case_limit=2, client_factory=factory)
    money = [r for r in result['trials'] if r['case_id'] == 'amount_units']
    assert len(money) == 2
    assert all(r['state'] == 'executed' and r['score']['measured_value_accuracy'] == 100 for r in money)
    assert manifest['binding']['environment'].get('duckdb') == '1.4.2'
