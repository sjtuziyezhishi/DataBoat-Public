import copy
import json
import unittest
from report_agent.agents.payload_transport import factor_schema_records, restore_schema_records
from report_agent.agents.codex_exec import CodexExecClient


class PayloadTransportTests(unittest.TestCase):
    def test_roundtrip_preserves_every_field_reference_type_and_order(self):
        records = [{'ref_id': f'schema:u9:column:dbo.Stock.c{i}', 'source_hash': 'a' * 64,
                    'verified': True, 'nullable': None, 'name': f'字段{i}', 'kind': 'decimal',
                    'relation_refs': [], 'ordinal': i} for i in range(40)]
        source = {'context': {'evidence': {'schema_records': records}},
                  'request': 'Preserve all columns', 'other': [False, 0, None]}
        before = copy.deepcopy(source)
        encoded = factor_schema_records(source)
        self.assertEqual(restore_schema_records(json.loads(json.dumps(encoded))), source)
        self.assertEqual(source, before)
        self.assertLess(len(json.dumps(encoded)), len(json.dumps(source)))

    def test_absent_and_different_values_are_not_promoted_to_common(self):
        rows = [{'ref_id': str(i), 'nullable': True if i else 1, 'common': 'x' * 100} for i in range(12)]
        del rows[2]['nullable']
        source = {'schema_records': rows}
        self.assertEqual(restore_schema_records(factor_schema_records(source)), source)

    def test_unrelated_user_objects_and_small_lists_remain_unchanged(self):
        source = {'schema_records': [{'name': 'one'}],
                  'notes': {'encoding': 'shared-fields-v1', 'common': {}, 'records': []}}
        self.assertEqual(factor_schema_records(source), source)
        self.assertEqual(restore_schema_records(source), source)

    def test_large_prompt_restores_to_exact_original_payload(self):
        rows = [{'ref_id': f'column:{i}', 'provenance': 'p' * 1000, 'type': 'decimal'} for i in range(600)]
        payload = {'context': {'evidence': {'schema_records': rows,
                   'source_sql_sha256': 'a' * 64}}, 'input': {'request': 'all fields'}}
        prompt = CodexExecClient._build_prompt('Generate SQL', payload)
        wire = json.loads(prompt.split('INPUT JSON:\n', 1)[1])
        self.assertEqual(restore_schema_records(wire), payload)
        self.assertIn('No columns or references have been omitted', prompt)
        self.assertLess(len(prompt), 100000)
