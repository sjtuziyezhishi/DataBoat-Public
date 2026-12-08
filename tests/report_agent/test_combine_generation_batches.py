"""Synthetic formal-generation snapshots; no external model or database."""
import hashlib
import importlib.util
import json
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace as N
import tempfile
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

from report_agent.evidence.index import EvidenceRecord, NormalizedEvidenceIndex
from report_agent.migration.generation_job import generate_report


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def write(path, value):
    Path(path).write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf8')


@dataclass
class Candidate:
    sql: str


@dataclass
class Review:
    verdict: str


@dataclass
class Bundle:
    sql_candidate: Candidate
    review_evidence: Review


class CombineGenerationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        raw = ('<WorkBook><Parameters><Parameter name="code"/></Parameters><TableDataMap>' + ''.join(
            '<TableData name="'+name+'" class="com.fr.data.impl.DBTableData">'
            '<Connection class="com.fr.data.impl.NameDatabaseConnection"><DatabaseName>U8</DatabaseName></Connection>'
            '<Query>SELECT TOP 10 code AS code FROM dbo.old_items</Query></TableData>'
            for name in ['a', 'b']) + '</TableDataMap><Report name="first"/><Report name="second"/></WorkBook>').encode()
        (self.root/'source.cpt').write_bytes(raw)
        records = []
        for name in ['a', 'b']:
            table = 'schema:u9:table:dbo.new_'+name
            records.extend([EvidenceRecord(table, 'u9', 'new_'+name, name, '', ('items', name, 'code'), (), 'synthetic'),
                EvidenceRecord('schema:u9:column:dbo.new_'+name+'.code', 'u9', 'code', name, table, ('items', name, 'code'), (), 'synthetic')])
        NormalizedEvidenceIndex(1, tuple(records), {'u9': 'synthetic'}, {}).save(self.root/'index.json')
        job = {'report_id':'combine-synthetic', 'source_cpt':'source.cpt', 'source_sha256':sha(self.root/'source.cpt'),
            'evidence_index':'index.json', 'target_connection':'TARGET_READONLY', 'codex_home':str(self.root/'auth'),
            'architecture':'monolithic_c', 'preparation':'planner_direct', 'model':'gpt-6.1-sol',
            'reasoning':'medium', 'max_rows':10, 'retrieval_budget':20}
        self.batches = []
        for number, name in enumerate(['a', 'b'], 1):
            current = {**job, 'output':'batch-'+name, 'generation_dataset_ids':[f'dataset-{number:03d}']}
            write(self.root/'job.json', current)
            result = N(bundle=Bundle(Candidate('SELECT TOP 10 code AS code FROM dbo.new_'+name), Review('needs_human')),
                total_tokens=12, usage_complete=True, usages=(), retries=0)
            with patch('report_agent.migration.generation_job.CodexVariantFactory') as factory:
                factory.return_value.build.return_value.run.return_value = result
                delivered = generate_report(self.root/'job.json', live=True)
            self.assertEqual(factory.return_value.build.return_value.run.call_count, 1)
            self.assertTrue(delivered['report_delivered'])
            self.batches.append(self.root/('batch-'+name))
        self.manifest = {'version':1, 'report_id':job['report_id'], 'source_cpt':'source.cpt',
            'source_sha256':job['source_sha256'], 'output':'combined', 'batches':[],
            'dataset_assignments':{'dataset-001':0, 'dataset-002':1}}
        self.refresh_manifest()

    def refresh_manifest(self):
        self.manifest['batches'] = [{'run_directory':str(p), 'checkpoint_sha256':sha(p/'checkpoint.json'),
            'result_sha256':sha(p/'result.json')} for p in self.batches]
        write(self.root/'combine.json', self.manifest)

    def combine(self):
        self.assertIsNotNone(importlib.util.find_spec('report_agent.migration.combine_generation'),
            'Formal deterministic batch composition entry point is missing')
        from report_agent.migration.combine_generation import combine_generation_batches
        return combine_generation_batches(self.root/'combine.json')

    def mutate_checkpoint(self, batch, change, *, rehash_controls=True):
        path = self.batches[batch]/'checkpoint.json'
        value = json.loads(path.read_text(encoding='utf8'))
        change(value)
        if rehash_controls:
            value['input_hash'] = hashlib.sha256(json.dumps(value['controls'], ensure_ascii=False, sort_keys=True).encode()).hexdigest()
            result_path = self.batches[batch]/'result.json'
            result = json.loads(result_path.read_text(encoding='utf8'))
            result['input_hash'] = value['input_hash']
            write(result_path, result)
        write(path, value)
        self.refresh_manifest()

    def test_composes_original_template_with_both_generated_queries_without_mutating_batches(self):
        before = {str(p):sha(p) for batch in self.batches for p in batch.rglob('*') if p.is_file()}
        with patch('report_agent.migration.generation_job.CodexVariantFactory') as factory:
            result = self.combine()
        factory.assert_not_called()
        raw = Path(result['delivery_file']).read_bytes()
        root = ET.fromstring(raw)
        queries = [node.text for node in root.findall('./TableDataMap/TableData/Query')]
        self.assertIn('dbo.new_a', queries[0]); self.assertIn('dbo.new_b', queries[1])
        self.assertEqual([r.get('name') for r in root.findall('./Report')], ['first', 'second'])
        self.assertEqual(root.find('./Parameters/Parameter').get('name'), 'code')
        self.assertEqual(before, {str(p):sha(p) for batch in self.batches for p in batch.rglob('*') if p.is_file()})
        self.assertFalse(result['business_approved']); self.assertFalse(result['database_accessed'])
        self.assertEqual(result['model_calls'], 0)
        self.assertEqual(json.loads((self.root/'combined/dataset-assignments.json').read_text()), self.manifest['dataset_assignments'])

    def test_rejects_wrong_source_sha_without_creating_output(self):
        self.manifest['source_sha256'] = 'a'*64; self.refresh_manifest()
        with self.assertRaisesRegex(ValueError, 'source|Source'): self.combine()
        self.assertFalse((self.root/'combined').exists())

    def test_rejects_wrong_checkpoint_and_result_pins(self):
        for name in ['checkpoint_sha256', 'result_sha256']:
            with self.subTest(name=name):
                self.refresh_manifest(); self.manifest['batches'][0][name] = 'a'*64
                write(self.root/'combine.json', self.manifest)
                with self.assertRaisesRegex(ValueError, 'fingerprint|SHA|sha256'): self.combine()
                self.assertFalse((self.root/'combined').exists())

    def test_rejects_unhashed_control_changes(self):
        self.mutate_checkpoint(1, lambda v:v['controls'].update(requirements='changed'), rehash_controls=False)
        with self.assertRaisesRegex(ValueError, 'input.hash|controls'): self.combine()

    def test_rejects_different_frozen_requirements_even_with_valid_hash(self):
        self.mutate_checkpoint(1, lambda v:v['controls'].update(requirements='changed'))
        with self.assertRaisesRegex(ValueError, 'requirements|controls'): self.combine()

    def test_rejects_missing_extra_invalid_and_not_requested_assignments(self):
        for assignment in [{'dataset-001':0}, {'dataset-001':0, 'dataset-002':1, 'dataset-003':0},
                {'dataset-001':0, 'dataset-002':True}, {'dataset-001':0, 'dataset-002':3},
                {'dataset-001':0, 'dataset-002':0}]:
            with self.subTest(assignment=assignment):
                self.manifest['dataset_assignments'] = assignment; self.refresh_manifest()
                with self.assertRaisesRegex(ValueError, 'assignment|requested|coverage'): self.combine()
                self.assertFalse((self.root/'combined').exists())

    def test_rejects_duplicate_assignment_json_keys(self):
        path = self.root/'combine.json'
        text = path.read_text(encoding='utf8').replace('"dataset-001": 0', '"dataset-001": 0, "dataset-001": 1')
        path.write_text(text, encoding='utf8')
        with self.assertRaisesRegex(ValueError, 'Duplicate|duplicate'): self.combine()

    def test_rejects_existing_output(self):
        (self.root/'combined').mkdir()
        (self.root/'combined/original.txt').write_text('untouched')
        with self.assertRaisesRegex(ValueError, 'exists'): self.combine()
        self.assertEqual((self.root/'combined/original.txt').read_text(), 'untouched')

    def test_row_cannot_borrow_other_rows_schema_refs_and_safely_remains_pending(self):
        refs = ['schema:u9:table:dbo.new_b', 'schema:u9:column:dbo.new_b.code']
        self.mutate_checkpoint(0, lambda v:v['items']['dataset-001'].update(schema_refs=refs))
        result = self.combine()
        raw = Path(result['delivery_file']).read_bytes()
        self.assertNotIn(b'dbo.new_a', raw)
        self.assertIn(b'WHERE 1 = 0', raw); self.assertIn(b'dbo.new_b', raw)
        self.assertIn('dataset-001', result['pending_dataset_ids'])
        self.assertEqual(result['composition_diagnostics'][0]['kind'], 'composition_sql_rejected')

    def test_unsafe_sql_is_pending_not_executed_or_silently_promoted(self):
        self.mutate_checkpoint(0, lambda v:v['items']['dataset-001'].update(sql='DELETE FROM dbo.new_a'))
        result = self.combine()
        self.assertEqual(result['delivery_state'], 'partial_with_pending')
        self.assertNotIn(b'DELETE', Path(result['delivery_file']).read_bytes())
        saved = json.loads((self.root/'combined/selected-items.json').read_text())
        self.assertEqual(saved['dataset-001']['sql'], 'DELETE FROM dbo.new_a')

    def test_failed_real_generation_still_delivers_full_pending_template(self):
        self.mutate_checkpoint(0, lambda v:v['items'].__setitem__('dataset-001',
            {'name':'a', 'state':'failed', 'error_type':'RuntimeError', 'message':'synthetic model failure'}))
        result = self.combine()
        self.assertTrue(result['report_delivered'])
        self.assertIn('dataset-001', result['pending_dataset_ids'])

    def test_safe_rejected_query_uses_formal_pending_interface_without_changing_saved_sql(self):
        model_sql = 'SELECT TOP 10 code AS Other FROM dbo.new_a'
        self.mutate_checkpoint(0, lambda v:v['items']['dataset-001'].update(
            state='failed', sql=None, safe_rejected_sql=model_sql))
        result = self.combine()
        raw = Path(result['delivery_file']).read_bytes()
        self.assertIn(b'dbo.new_a', raw)
        self.assertIn(b'CAST(NULL AS', raw)
        status = json.loads((self.root/'combined/delivery-status.json').read_text())
        self.assertEqual(status['datasets'][0]['pending_output_fields'], ['code'])
        self.assertEqual(status['datasets'][0]['state'], 'model_candidate_pending_review')
        self.assertEqual(json.loads((self.root/'combined/selected-items.json').read_text())['dataset-001']['safe_rejected_sql'], model_sql)

    def test_rejects_implementation_change_in_formal_gate_even_when_rehashed(self):
        def change(value):
            implementation = value['controls']['implementation']
            key = next(k for k in implementation if k.replace('\\', '/') == 'report_agent/reporting/finereport_parameters.py')
            implementation[key] = 'a'*64
        self.mutate_checkpoint(1, change)
        with self.assertRaisesRegex(ValueError, 'implementation'): self.combine()
        self.assertFalse((self.root/'combined').exists())

    def test_reports_only_explicit_implementation_exceptions_including_cross_os_paths(self):
        def change(value):
            implementation = {k.replace('\\', '/'):v for k, v in value['controls']['implementation'].items()}
            implementation['report_agent/migration/generation_job.py'] = 'a'*64
            implementation.pop('report_agent/migration/combine_generation.py', None)
            value['controls']['implementation'] = implementation
        self.mutate_checkpoint(1, change)
        result = self.combine()
        self.assertFalse(result['identical_implementation'])
        self.assertEqual({r['file'] for r in result['implementation_differences']},
            {'report_agent/migration/generation_job.py', 'report_agent/migration/combine_generation.py'})

    def test_checks_current_gate_implementation_against_original_batches(self):
        from report_agent.migration.combine_generation import _current_implementation
        current = _current_implementation()
        current['report_agent/reporting/finereport_parameters.py'] = 'b'*64
        with patch('report_agent.migration.combine_generation._current_implementation', return_value=current):
            with self.assertRaisesRegex(ValueError, 'implementation'): self.combine()

    def test_rejects_tampered_source_snapshot_evidence_index_and_delivery(self):
        for name in ['inputs/source.cpt', 'inputs/evidence-index.json', 'delivery']:
            with self.subTest(name=name):
                batch = self.batches[0]
                result = json.loads((batch/'result.json').read_text())
                path = Path(result['delivery_file']) if name == 'delivery' else batch/name
                original = path.read_bytes()
                if name == 'inputs/evidence-index.json':
                    value = json.loads(original)
                    value['records'][0]['source_hash'] = 'changed'
                    write(path, value)
                else:
                    path.write_bytes(original+b' ')
                with self.assertRaises(ValueError): self.combine()
                self.assertFalse((self.root/'combined').exists())
                path.write_bytes(original)

    def test_unregistered_refs_cannot_be_used_as_new_authorization(self):
        self.mutate_checkpoint(0, lambda v:v['items']['dataset-001'].update(schema_refs=[
            'schema:u9:table:dbo.hidden', 'schema:u9:column:dbo.hidden.code'],
            sql='SELECT TOP 10 code AS code FROM dbo.hidden'))
        result = self.combine()
        self.assertIn('dataset-001', result['pending_dataset_ids'])
        self.assertNotIn(b'dbo.hidden', Path(result['delivery_file']).read_bytes())
        self.assertIn('own frozen evidence', result['composition_diagnostics'][0]['message'])

    def test_holds_original_nonblocking_generation_lock_without_creating_output(self):
        from report_agent.requirements.workflow import _lock
        batch = self.batches[0]
        with _lock(batch.parent/('.'+batch.name+'.generation.lock')):
            with self.assertRaises((OSError, BlockingIOError)): self.combine()
        self.assertFalse((self.root/'combined').exists())

    def test_input_mutation_during_composition_is_detected_before_output_creation(self):
        from report_agent.migration.combine_generation import _selected_items
        def changing_inputs(*args):
            result = _selected_items(*args)
            path = self.batches[0]/'checkpoint.json'
            path.write_bytes(path.read_bytes()+b' ')
            return result
        with patch('report_agent.migration.combine_generation._selected_items', side_effect=changing_inputs):
            with self.assertRaisesRegex(ValueError, 'snapshot changed'): self.combine()
        self.assertFalse((self.root/'combined').exists())

    def test_static_module_subset_summaries_preserve_overlap_and_selected_scope(self):
        # Shape of actual formal static-module controls; no captured enterprise
        # definition is needed to exercise frozen-summary composition policy.
        summary = {'state':'unavailable', 'error_type':'ValueError', 'business_verified':False}
        def change_first(value):
            value['controls']['static_module_evidence']['summary'].update(configured=True,
                datasets={'dataset-001':summary, 'dataset-002':summary})
            value['controls']['preflight_technical_tasks'] = []
        def change_second(value):
            value['controls']['static_module_evidence']['summary'].update(configured=True,
                datasets={'dataset-002':summary})
        self.mutate_checkpoint(0, change_first)
        self.mutate_checkpoint(1, change_second)
        result = self.combine()
        self.assertTrue(result['report_delivered'])
        self.assertEqual(result['pending_dataset_ids'], [])

    def test_static_module_missing_assigned_or_conflicting_overlap_is_rejected(self):
        first = json.loads((self.batches[0]/'checkpoint.json').read_text())
        second = json.loads((self.batches[1]/'checkpoint.json').read_text())
        for state in ['missing', 'conflicting']:
            with self.subTest(state=state):
                for batch, original in zip(self.batches, [first, second]): write(batch/'checkpoint.json', original)
                for batch, dataset_id in enumerate(['dataset-001', 'dataset-002']):
                    def change(value, dataset_id=dataset_id):
                        value['controls']['static_module_evidence']['summary'].update(configured=True,
                            datasets={dataset_id:{'bundle_sha256':'a'*64}, 'dataset-002':{'bundle_sha256':'a'*64}})
                    self.mutate_checkpoint(batch, change)
                def break_second(value):
                    summaries = value['controls']['static_module_evidence']['summary']['datasets']
                    if state == 'missing': summaries.pop('dataset-002')
                    else: summaries['dataset-002']['bundle_sha256'] = 'b'*64
                self.mutate_checkpoint(1, break_second)
                with self.assertRaisesRegex(ValueError, 'static module'): self.combine()
                self.assertFalse((self.root/'combined').exists())

    def test_unselected_failed_rows_remain_archived_without_blocking_selected_rows(self):
        self.mutate_checkpoint(0, lambda v:v['items'].__setitem__('dataset-002',
            {'name':'b', 'state':'failed', 'error_type':'TokenBudgetExceeded'}))
        path = self.batches[0]/'result.json'
        result = json.loads(path.read_text())
        result['technical_tasks'].append({'kind':'generation_budget_unavailable', 'dataset_id':'dataset-002',
            'owner':'framework_manager', 'requires_company_answer':False})
        write(path, result); self.refresh_manifest()
        result = self.combine()
        self.assertEqual(result['pending_dataset_ids'], [])
        self.assertEqual(json.loads((self.root/'combined/delivery-status.json').read_text())['technical_tasks'], [])
        frozen = json.loads((self.root/'combined/inputs/batch-000/checkpoint.json').read_text())
        self.assertEqual(frozen['items']['dataset-002']['error_type'], 'TokenBudgetExceeded')

    def test_invalid_row_refs_still_deliver_pending_instead_of_crashing_after_output_creation(self):
        for invalid in [None, [{'ref':'not-text'}]]:
            with self.subTest(refs=invalid):
                self.manifest['output'] = 'combined-'+str(len(str(invalid)))
                self.mutate_checkpoint(0, lambda v:v['items']['dataset-001'].update(schema_refs=invalid))
                result = self.combine()
                self.assertTrue(result['report_delivered'])
                self.assertIn('dataset-001', result['pending_dataset_ids'])


if __name__ == '__main__':
    unittest.main()
