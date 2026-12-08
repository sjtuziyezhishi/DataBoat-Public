import hashlib
import json
from copy import deepcopy
from pathlib import Path
import tempfile
import unittest

from report_agent.evaluation.benchmark_validity_job import validate_benchmark_job
from report_agent.evaluation.migration_chain import DIMENSIONS


class ValidityJobTests(unittest.TestCase):
    def test_self_declared_scope_cannot_drop_a_real_source_template_binding(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            def store(name,raw):
                p=root/name;p.write_bytes(raw if isinstance(raw,bytes) else json.dumps(raw).encode())
                return str(p),hashlib.sha256(p.read_bytes()).hexdigest()
            source,sha=store('source.cpt',b'''<WorkBook><TableDataMap><TableData name="v">
                <Query>SELECT id, critical FROM source_table</Query></TableData></TableDataMap>
                <Report><CellElementList><C c="0" r="0"><O t="DSColumn">
                <Attributes dsName="v" columnName="critical"/></O></C></CellElementList></Report></WorkBook>''')
            receipt={'cpt_sha256':sha,'complete':True,'truncated':False,'context':{
                'target_id':'fixture','data_version':'v1','parameters':{}},'views':{
                'v':{'columns':[{'name':'id','type':'integer'}],'rows':[[1]]}}}
            ref,rs=store('receipt.json',receipt)
            scope,ss=store('scope.json',{'reference_fields':{'v':['id']},'required_fields':{'v':['id']},
                'scored_fields':{'v':['id']},'exclusions':[],'unresolved_dependencies':[]})
            control,cs=store('control.json',{'source_cpt':source,'output':'old'})
            baseline,bs=store('baseline.json',{'source_cpt':source,'output':'new'})
            case={'case_id':'one','family_id':'family','source_file':source,'source_sha256':sha,
                'reference_cpt_file':source,'reference_cpt_sha256':sha,'scope_file':scope,'scope_sha256':ss,
                'control_job_file':control,'control_job_sha256':cs,'baseline_job_file':baseline,
                'baseline_job_sha256':bs,'scenarios':[{'id':'a','reference_file':ref,'reference_sha256':rs,
                    'reference_after_file':ref,'reference_after_sha256':rs,'views':[{'id':'v'}]}]}
            job,_=store('job.json',{'cases':[case]})
            result=validate_benchmark_job(job,root/'output')
            self.assertFalse(result['technical_ready'])
            self.assertEqual(result['checks'][0]['source_template_scope']['missing_declared_required_fields'],
                             [{'dataset':'v','field':'critical'}])

    def test_complete_pinned_parameterless_fixture_and_missing_parameter_scenarios(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            def store(name,raw):
                p=root/name;p.write_bytes(raw if isinstance(raw,bytes) else json.dumps(raw).encode())
                return str(p),hashlib.sha256(p.read_bytes()).hexdigest()
            source,sha=store('source.cpt',b'<WorkBook><TableDataMap><TableData name="v"><Query>SELECT 1 AS id</Query></TableData></TableDataMap></WorkBook>')
            reference={'cpt_sha256':sha,'complete':True,'truncated':False,'context':{
                'target_id':'fixture','data_version':'v1','parameters':{}},'views':{
                    'v':{'columns':[{'name':'id','type':'integer'}],'rows':[[1]]}}}
            ref,ref_sha=store('receipt.json',reference)
            sc,sc_sha=store('scope.json',{'reference_fields':{'v':['id']},'required_fields':{'v':['id']},
                'scored_fields':{'v':['id']},'exclusions':[],'unresolved_dependencies':[]})
            control,cs=store('control.json',{'source_cpt':source,'output':'old'})
            baseline,bs=store('baseline.json',{'source_cpt':source,'output':'new'})
            case={'case_id':'one','family_id':'family','source_file':source,'source_sha256':sha,
                'reference_cpt_file':source,'reference_cpt_sha256':sha,'scope_file':sc,'scope_sha256':sc_sha,
                'control_job_file':control,'control_job_sha256':cs,'baseline_job_file':baseline,
                'baseline_job_sha256':bs,'scenarios':[{'id':'first','reference_file':ref,
                'reference_sha256':ref_sha,'reference_after_file':ref,'reference_after_sha256':ref_sha,
                'views':[{'id':'v'}]}]}
            job,_=store('job.json',{'cases':[case]})
            result=validate_benchmark_job(job,root/'out')
            self.assertTrue(result['technical_ready'])
            self.assertFalse(result['ready_for_claimed_business_accuracy'])
            self.assertEqual(result['model_calls'],0)
            self.assertEqual(result['database_calls'],0)
            self.assertFalse(result['business_approved'])
            self.assertFalse(result['checks'][0]['migration_chain_audit']['contract_complete'])
            # A named semantic signoff alone must no longer establish a pure
            # migration reference; its source-to-target chain is still absent.
            sem,sem_sha=store('semantic.json',{'state':'independently_reviewed',
                'source_cpt_sha256':sha,'reference_cpt_sha256':sha,
                'reviewer':'synthetic-test-reviewer','evidence_refs':['synthetic']})
            case.update(semantic_review_file=sem,semantic_review_sha256=sem_sha)
            job,_=store('job.json',{'cases':[case]})
            weak=validate_benchmark_job(job,root/'weak-review')
            self.assertTrue(weak['technical_ready'])
            self.assertFalse(weak['ready_for_claimed_business_accuracy'])
            self.assertIn('migration_chain_alignment_unverified',weak['cases'][0]['business_blockers'])
            self.assertFalse(weak['checks'][0]['semantic_review_audit']['record_valid'])
            proof={'status':'supported','source_rule':'synthetic source','target_rule':'synthetic target',
                'rationale':'synthetic test fixture only','evidence':[{'file':sc,'sha256':sc_sha}]}
            chain,chain_sha=store('chain.json',{'schema_version':1,'source_cpt_sha256':sha,
                'reference_cpt_sha256':sha,'chains':[{'source_dataset':'v','target_dataset':'v',
                    'dimensions':{key:proof for key in DIMENSIONS},
                    'fields':[{'source_field':'id','target_field':'id',**proof}]}]})
            case.update(migration_chain_file=chain,migration_chain_sha256=chain_sha)
            job,_=store('job.json',{'cases':[case]})
            still_weak=validate_benchmark_job(job,root/'chain-with-weak-review')
            self.assertTrue(still_weak['checks'][0]['migration_chain_audit']['contract_complete'])
            self.assertFalse(still_weak['ready_for_claimed_business_accuracy'])
            sem,sem_sha=store('semantic-technical.json',{'review_kind':'technical_independent',
                'source_cpt_sha256':sha,'reference_cpt_sha256':sha,'rules':[{
                    'id':'synthetic','status':'supported','rationale':'synthetic test only',
                    'evidence':[{'file':sc,'sha256':sc_sha}]}]})
            case.update(semantic_review_file=sem,semantic_review_sha256=sem_sha,
                        required_semantic_rule_ids=['synthetic'])
            job,_=store('job.json',{'cases':[case]})
            complete=validate_benchmark_job(job,root/'complete-synthetic-record')
            self.assertTrue(complete['ready_for_claimed_business_accuracy'])
            self.assertFalse(complete['business_approved'])
            guard='SELECT 0 AS violations';guard_sha=hashlib.sha256(guard.encode()).hexdigest()
            execution,execution_sha=store('execution.json',{'reference_cpt_sha256':sha,'resources':{'v':{
                'reference_preconditions':[{'id':'guard','query':guard,'query_sha256':guard_sha,'purpose':'synthetic'}]}}})
            case.update(execution_contract_file=execution,execution_contract_sha256=execution_sha)
            guarded=deepcopy(reference)
            guarded['execution_provenance']={'v':{'reference_preconditions':{phase:[{
                'id':'guard','query_sha256':guard_sha,'bound_query_sha256':guard_sha,
                'phase':phase,'passed':True,'observed':{'columns':[{'name':'violations','type':'integer'}],
                    'rows':[[0]]}}] for phase in ['before','after']}}}
            for variant in ['valid','wrong-bound-query','wrong-phase','missing','nonzero']:
                measured=deepcopy(guarded)
                observations=measured['execution_provenance']['v']['reference_preconditions']
                if variant=='wrong-bound-query':observations['before'][0]['bound_query_sha256']='0'*64
                if variant=='wrong-phase':observations['after'][0]['phase']='before'
                if variant=='missing':observations['after']=[]
                if variant=='nonzero':observations['before'][0]['observed']['rows']=[[2]]
                measured_file,measured_sha=store('receipt-'+variant+'.json',measured)
                case['scenarios'][0].update(reference_file=measured_file,reference_sha256=measured_sha,
                    reference_after_file=measured_file,reference_after_sha256=measured_sha)
                job,_=store('job.json',{'cases':[case]})
                if variant=='valid':
                    self.assertTrue(validate_benchmark_job(job,root/variant)['ready_for_claimed_business_accuracy'])
                else:
                    with self.assertRaisesRegex(ValueError,'precondition'):
                        validate_benchmark_job(job,root/variant)
            with self.assertRaises(FileExistsError):validate_benchmark_job(job,root/'out')
            (root/'scope.json').write_text('{}')
            with self.assertRaises(ValueError):validate_benchmark_job(job,root/'bad')
            self.assertFalse((root/'bad').exists())


if __name__=='__main__':unittest.main()
