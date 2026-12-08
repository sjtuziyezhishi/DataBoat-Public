import hashlib,json,tempfile,unittest
from pathlib import Path
from types import SimpleNamespace as N
from dataclasses import dataclass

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
from unittest.mock import patch
from report_agent.evidence.index import NormalizedEvidenceIndex,EvidenceRecord
from report_agent.migration.generation_job import generate_report


class GenerationJobTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
        raw=b'<WorkBook><TableDataMap><TableData name="detail" class="com.fr.data.impl.DBTableData"><Connection class="com.fr.data.impl.NameDatabaseConnection"><DatabaseName>U8</DatabaseName></Connection><Query>SELECT TOP 10 code AS code FROM dbo.old_items</Query></TableData></TableDataMap><Report name="page"/></WorkBook>'
        (self.root/'source.cpt').write_bytes(raw)
        refs=['schema:u9:table:dbo.new_items','schema:u9:column:dbo.new_items.code']
        index=NormalizedEvidenceIndex(1,tuple(EvidenceRecord(r,'u9','new_items' if i==0 else 'code','items','' if i==0 else refs[0],('items','code'),(),'fixture') for i,r in enumerate(refs)),{'u9':'fixture'},{})
        index.save(self.root/'index.json')
        self.job={'report_id':'cold-generation','source_cpt':'source.cpt','source_sha256':hashlib.sha256(raw).hexdigest(),
            'evidence_index':'index.json','output':'run','target_connection':'TARGET_READONLY','codex_home':str(self.root/'auth'),
            'architecture':'monolithic_c','preparation':'planner_direct','model':'gpt-6.1-sol','reasoning':'medium','max_rows':10,'retrieval_budget':20}
        self.write()

    def write(self):(self.root/'job.json').write_text(json.dumps(self.job),encoding='utf8')
    def tearDown(self):self.tmp.cleanup()

    def test_source_semantic_context_reaches_actual_formal_factory(self):
        p={'version':1,'source':{'manifest_sha256':'a'*64,'release':'2026-12-02'},
           'schema_refs':['schema:u9:column:dbo.new_items.code'],
           'topics':[{'id':'items','meaning':'Item code is not the internal ID'}],
           'field_bindings':[{'schema_ref':'schema:u9:column:dbo.new_items.code','property_kind':'scalar'}],
           'variants':[],'view_context':[]}
        p['sha256']=hashlib.sha256(json.dumps(p,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest()
        from dataclasses import replace
        index=NormalizedEvidenceIndex.load(self.root/'index.json')
        replace(index,config={**index.config,'source_semantic_context':p}).save(self.root/'index.json')
        preflight=generate_report(self.root/'job.json')
        self.assertEqual(preflight['source_semantic_context']['sha256'],p['sha256'])
        bundle=Bundle(Candidate('SELECT TOP 10 code AS code FROM dbo.new_items'),Review('needs_human'))
        with patch('report_agent.migration.generation_job.CodexVariantFactory') as factory:
            factory.return_value.build.return_value.run.return_value=N(bundle=bundle,total_tokens=12,usage_complete=True,usages=(),retries=0)
            generate_report(self.root/'job.json',live=True)
        context=factory.call_args.args[1]
        self.assertEqual(context.to_dict('monolithic')['evidence']['source_semantic_context'],p)
        self.assertNotIn('source_semantic_context',context.to_dict('reviewer')['evidence'])

    def test_preflight_does_not_call_model_or_claim_a_generated_report(self):
        with patch('report_agent.migration.generation_job.CodexVariantFactory') as factory:
            result=generate_report(self.root/'job.json')
        factory.assert_not_called();self.assertEqual(result['state'],'preflight')
        self.assertFalse((self.root/'run/candidate.cpt').exists())

    def test_optional_semantic_memory_is_frozen_in_generation_context(self):
        from report_agent.knowledge.store import KnowledgeStore
        knowledge=KnowledgeStore(self.root/'knowledge.sqlite')
        knowledge.put(dict(entry_id='code',version=1,term='code',kind='mapping',role='it',reviewer='fixture',
            status='approved',source_id='fixture',organization='org',schema_sha256='c'*64,valid_from='2026-01-01',
            scope=['field:code'],raw_feedback_refs=['fixture:1'],content={'column':'dbo.new_items.code'}))
        context=dict(database='knowledge.sqlite',terms=['code'],source_id='fixture',organization='org',
            schema_sha256='c'*64,on_date='2026-11-16',scope=['field:code'])
        (self.root/'knowledge.json').write_text(json.dumps(context),encoding='utf8')
        self.job['semantic_knowledge_file']='knowledge.json';self.write()
        preflight=generate_report(self.root/'job.json')
        self.assertEqual(preflight['semantic_knowledge']['entry_count'],1)
        bundle=Bundle(Candidate('SELECT TOP 10 code AS code FROM dbo.new_items'), Review('needs_human'))
        result=N(bundle=bundle,total_tokens=12,usage_complete=True,usages=(),retries=0)
        with patch('report_agent.migration.generation_job.CodexVariantFactory') as factory:
            factory.return_value.build.return_value.run.return_value=result
            generate_report(self.root/'job.json',live=True)
        self.assertTrue(any(g['id'].startswith('semantic:') for g in factory.call_args.args[1].human_guides))
        snapshot=json.loads((self.root/'run/inputs/semantic-knowledge.json').read_text(encoding='utf8'))
        self.assertEqual(snapshot['receipt']['entries'][0]['entry_id'],'code')

    def test_source_wildcard_still_hands_original_template_field_bindings_to_every_generation_role(self):
        raw=b'<WorkBook><TableDataMap><TableData name="detail"><Connection class="com.fr.data.impl.NameDatabaseConnection"><DatabaseName>U8</DatabaseName></Connection><Query>SELECT I.* FROM dbo.old_items I</Query></TableData><TableData name="other" class="com.fr.data.impl.EmbeddedTableData"/></TableDataMap><Report name="page"><Cell dsName="detail" columnName="code"/><Cell dsName="detail" columnName="label"/><Cell dsName="other" columnName="foreign_field"/></Report></WorkBook>'
        (self.root/'source.cpt').write_bytes(raw);self.job['source_sha256']=hashlib.sha256(raw).hexdigest();self.write()
        bundle=Bundle(Candidate('SELECT TOP 10 code AS code FROM dbo.new_items'), Review('needs_human'))
        result=N(bundle=bundle,total_tokens=12,usage_complete=True,usages=(),retries=0)
        with patch('report_agent.migration.generation_job.CodexVariantFactory') as factory:
            factory.return_value.build.return_value.run.return_value=result
            generate_report(self.root/'job.json',live=True)
        context=factory.call_args.args[1]
        for role in ['requirement','planner','worker','monolithic','data_expert']:
            source=context.to_dict(role)['evidence']['source_template_field_bindings']
            self.assertEqual(source['source_cpt_sha256'],self.job['source_sha256'])
            self.assertEqual(source['source_sql_sha256'],hashlib.sha256(b'SELECT I.* FROM dbo.old_items I').hexdigest())
            self.assertEqual([f['column_name'] for f in source['fields']],['code','label'])
            self.assertFalse(source['complete']);self.assertFalse(source['database_schema_verified'])
        self.assertNotIn('source_template_field_bindings',context.to_dict('supervisor')['evidence'])

    def test_independent_source_projection_is_fingerprint_bound(self):
        import xml.etree.ElementTree as ET
        from report_agent.migration.generation_job import _source_contracts
        raw=(self.root/'source.cpt').read_bytes();sql=ET.fromstring(raw).findtext('./TableDataMap/TableData/Query')
        record={'dataset_name':'detail','source_cpt_sha256':hashlib.sha256(raw).hexdigest(),'source_sql_sha256':hashlib.sha256(sql.encode()).hexdigest(),'verified':True,'columns':['code']}
        self.assertEqual(_source_contracts([record],raw)['detail']['columns'],['code'])
        for key,value in [('source_cpt_sha256','bad'),('source_sql_sha256','bad'),('verified',False),('columns',[])]:
            with self.assertRaises(ValueError):_source_contracts([{**record,key:value}],raw)

    def test_live_connects_formal_factory_to_cpt_assembly(self):
        class Row:
            def to_dict(self):return {'sql':'SELECT TOP 10 code AS code FROM dbo.new_items'}
        bundle=Bundle(Candidate('SELECT TOP 10 code AS code FROM dbo.new_items'), Review('needs_human'))
        result=N(bundle=bundle,total_tokens=12,usage_complete=True,usages=(),retries=0)
        with patch('report_agent.migration.generation_job.CodexVariantFactory') as factory:
            factory.return_value.build.return_value.run.return_value=result
            receipt=generate_report(self.root/'job.json',live=True)
        self.assertEqual(receipt['state'],'candidate_generated')
        raw=(self.root/'run/candidate.cpt').read_bytes()
        self.assertIn(b'dbo.new_items',raw);self.assertNotIn(b'dbo.old_items',raw)
        self.assertIn(b'TARGET_READONLY',raw);self.assertIn(b'name="page"',raw)
        self.assertFalse(receipt['human_approved']);self.assertFalse(receipt['database_accessed'])

    def test_fingerprint_mismatch_is_rejected_before_spending_tokens(self):
        self.job['source_sha256']='a'*64;self.write()
        with patch('report_agent.migration.generation_job.CodexVariantFactory') as factory:
            with self.assertRaisesRegex(ValueError,'fingerprint'):generate_report(self.root/'job.json',live=True)
        factory.assert_not_called()

    def test_unsafe_candidate_cannot_be_assembled(self):
        bundle=Bundle(Candidate('DELETE FROM dbo.new_items'),Review('needs_human'))
        result=N(bundle=bundle,total_tokens=12,usage_complete=True,usages=(),retries=0)
        with patch('report_agent.migration.generation_job.CodexVariantFactory') as factory:
            factory.return_value.build.return_value.run.return_value=result
            receipt=generate_report(self.root/'job.json',live=True)
        self.assertEqual(receipt['state'],'generation_blocked')
        self.assertFalse((self.root/'run/candidate.cpt').exists())
        self.assertTrue((self.root/'run/result.json').exists())

    def test_changed_requirements_cannot_resume_old_generated_sql(self):
        bundle=Bundle(Candidate('SELECT TOP 10 code AS code FROM dbo.new_items'),Review('needs_human'))
        result=N(bundle=bundle,total_tokens=12,usage_complete=True,usages=(),retries=0)
        with patch('report_agent.migration.generation_job.CodexVariantFactory') as factory:
            factory.return_value.build.return_value.run.return_value=result
            generate_report(self.root/'job.json',live=True)
        (self.root/'requirements.md').write_text('New company scope',encoding='utf8')
        self.job['requirements_file']='requirements.md';self.write()
        with self.assertRaisesRegex(ValueError,'input hash'):
            generate_report(self.root/'job.json',live=True,resume=True)

    def test_preflight_records_the_same_evidence_budget_as_live(self):
        self.job.update(table_budget=2,max_schema_records=50);self.write()
        result=generate_report(self.root/'job.json')
        self.assertIn('dataset-001',result['evidence_preparation'])
        self.assertGreater(result['evidence_preparation']['dataset-001']['schema_records'],0)
        self.job['table_budget']=0;self.write()
        with self.assertRaisesRegex(ValueError,'table_budget'):
            generate_report(self.root/'job.json')

    def test_failed_model_still_delivers_template_with_explicit_pending_query(self):
        with patch('report_agent.migration.generation_job.CodexVariantFactory') as factory:
            factory.return_value.build.return_value.run.side_effect=RuntimeError('model unavailable')
            result=generate_report(self.root/'job.json',live=True)
        self.assertTrue(result['report_delivered'])
        self.assertFalse(result['candidate_generated'])
        self.assertEqual(result['delivery_state'],'partial_with_pending')
        raw=Path(result['delivery_file']).read_bytes()
        self.assertIn(b'name="page"',raw)
        self.assertIn(b'WHERE 1 = 0',raw)
        self.assertNotIn(b'dbo.old_items',raw)
        pending=json.loads((self.root/'run/pending-review.json').read_text())
        self.assertEqual(pending['datasets'][0]['name'],'detail')
        self.assertFalse(pending['datasets'][0]['business_approved'])

    def test_unsafe_model_output_is_replaced_in_delivery_not_executed(self):
        bundle=Bundle(Candidate('DELETE FROM dbo.new_items'),Review('needs_human'))
        result=N(bundle=bundle,total_tokens=12,usage_complete=True,usages=(),retries=0)
        with patch('report_agent.migration.generation_job.CodexVariantFactory') as factory:
            factory.return_value.build.return_value.run.return_value=result
            receipt=generate_report(self.root/'job.json',live=True)
        raw=Path(receipt['delivery_file']).read_bytes()
        self.assertNotIn(b'DELETE',raw)
        self.assertFalse(receipt['candidate_generated'])

    def test_delivery_of_success_does_not_relabel_as_partial(self):
        bundle=Bundle(Candidate('SELECT TOP 10 code AS code FROM dbo.new_items'),Review('needs_human'))
        result=N(bundle=bundle,total_tokens=12,usage_complete=True,usages=(),retries=0)
        with patch('report_agent.migration.generation_job.CodexVariantFactory') as factory:
            factory.return_value.build.return_value.run.return_value=result
            receipt=generate_report(self.root/'job.json',live=True)
        self.assertEqual(receipt['delivery_state'],'all_queries_generated')
        self.assertTrue(receipt['report_delivered'])
        self.assertFalse(receipt['human_approved'])

    def test_evidence_selection_failure_is_deliverable_without_a_model_call(self):
        with patch('report_agent.migration.generation_job.EnterpriseEvidenceRetriever.retrieve_dataset',side_effect=ValueError('no candidates')):
            with patch('report_agent.migration.generation_job.CodexVariantFactory') as factory:
                receipt=generate_report(self.root/'job.json',live=True)
        factory.assert_not_called()
        self.assertTrue(receipt['report_delivered'])
        self.assertFalse(receipt['candidate_generated'])
        self.assertEqual(receipt['pending_dataset_ids'],['dataset-001'])

    def test_safe_rejected_model_sql_is_preserved_for_scoring_not_replaced_by_null(self):
        from report_agent.agents.base import RetryableGenerationError
        sql='SELECT TOP 10 code AS code, code AS extra FROM dbo.new_items'
        error=RetryableGenerationError('unexpected output',artifact=Bundle(Candidate(sql),Review('needs_human')),
                                       validation_error='unexpected source output columns: extra')
        with patch('report_agent.migration.generation_job.CodexVariantFactory') as factory:
            factory.return_value.build.return_value.run.side_effect=error
            result=generate_report(self.root/'job.json',live=True)
        self.assertFalse(result['candidate_generated'])
        self.assertEqual(result['delivery_state'],'partial_with_pending')
        self.assertIn(b'dbo.new_items',Path(result['delivery_file']).read_bytes())
        states=json.loads((self.root/'run/delivery-status.json').read_text())
        self.assertEqual(states['datasets'][0]['state'],'model_candidate_pending_review')
        self.assertFalse(states['datasets'][0]['placeholder_query'])

    def test_semantic_rejection_cannot_smuggle_unsafe_sql_into_delivery(self):
        from report_agent.agents.base import RetryableGenerationError
        error=RetryableGenerationError('bad output',artifact=Bundle(Candidate('DELETE FROM dbo.new_items'),Review('needs_human')),
                                       validation_error='unexpected source output columns: extra')
        with patch('report_agent.migration.generation_job.CodexVariantFactory') as factory:
            factory.return_value.build.return_value.run.side_effect=error
            result=generate_report(self.root/'job.json',live=True)
        self.assertNotIn(b'DELETE',Path(result['delivery_file']).read_bytes())

    def test_resume_preserves_earlier_delivery_and_returns_new_revision(self):
        bundle=Bundle(Candidate('SELECT TOP 10 code AS code FROM dbo.new_items'),Review('needs_human'))
        success=N(bundle=bundle,total_tokens=12,usage_complete=True,usages=(),retries=0)
        with patch('report_agent.migration.generation_job.CodexVariantFactory') as factory:
            factory.return_value.build.return_value.run.side_effect=[RuntimeError('temporary'),success]
            first=generate_report(self.root/'job.json',live=True)
            old_path=Path(first['delivery_file']);old_bytes=old_path.read_bytes()
            second=generate_report(self.root/'job.json',live=True,resume=True)
        self.assertTrue(second['candidate_generated'])
        self.assertNotEqual(first['delivery_file'],second['delivery_file'])
        self.assertEqual(old_path.read_bytes(),old_bytes)
        self.assertTrue((old_path.parent/'delivery-status.json').exists())

    def test_pending_model_query_keeps_rows_and_adds_missing_template_fields(self):
        from report_agent.agents.base import RetryableGenerationError
        from report_agent.ingestion.finereport_xml import parse_finereport_xml
        raw=(self.root/'source.cpt').read_bytes().replace(b'code AS code FROM',b'code AS code, code AS Missing FROM')
        (self.root/'source.cpt').write_bytes(raw);self.job['source_sha256']=hashlib.sha256(raw).hexdigest();self.write()
        error=RetryableGenerationError('missing output',artifact=Bundle(Candidate('SELECT TOP 10 code AS code FROM dbo.new_items'),Review('needs_human')),
                                       validation_error='missing source output columns: missing')
        with patch('report_agent.migration.generation_job.CodexVariantFactory') as factory:
            factory.return_value.build.return_value.run.side_effect=error
            result=generate_report(self.root/'job.json',live=True)
        query=parse_finereport_xml(Path(result['delivery_file']).read_bytes()).findtext('./TableDataMap/TableData/Query')
        self.assertIn('dbo.new_items',query)
        self.assertIn('AS [Missing]',query)
        self.assertNotIn('WHERE 1 = 0',query)
        status=json.loads((self.root/'run/delivery-status.json').read_text())
        self.assertEqual(status['datasets'][0]['pending_output_fields'],['Missing'])
