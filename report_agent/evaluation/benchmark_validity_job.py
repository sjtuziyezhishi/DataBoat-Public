"""Pinned file-driven benchmark validity checks. Never calls models or databases."""
import hashlib
import json
from pathlib import Path
import tempfile

from report_agent.ingestion.cpt import parse_cpt
from .baseline_contract import audit_baseline_preservation
from .field_scope_audit import audit_field_scope
from .benchmark_validity import check_reference_controls, assess_benchmark_readiness, parameter_fingerprint
from .result_equivalence import compare_receipts
from .migration_chain import audit_migration_chains
from report_agent.reporting.business_scope import inspect_business_scope
from .semantic_review import audit_semantic_review
from .reference_preconditions import zero_violation_table, prepare_reference_preconditions


def validate_benchmark_job(job_path,output):
    job_path=Path(job_path).resolve();output=Path(output).resolve()
    if output.exists():raise FileExistsError('Benchmark validity output already exists')
    raw=job_path.read_bytes();job=json.loads(raw.decode('utf-8-sig'));cases=[];records=[]
    def pinned(item,key):
        path=(job_path.parent/item[key+'_file']).resolve()
        if path.stat().st_size>64*1024*1024:raise ValueError('Validity artifact exceeds budget')
        data=path.read_bytes();digest=hashlib.sha256(data).hexdigest()
        if digest!=item.get(key+'_sha256'):raise ValueError('Pinned validity input changed: '+key)
        return path,data
    for case in job['cases']:
        source,_=pinned(case,'source');source_report=parse_cpt(source)
        reference_path,_=pinned(case,'reference_cpt');reference_report=parse_cpt(reference_path)
        scope_path,scope_raw=pinned(case,'scope');scope_inputs=json.loads(scope_raw)
        scope=audit_field_scope(**scope_inputs)
        template=inspect_business_scope(source.read_bytes())
        authored={(dataset,field) for dataset,fields in template['fields'].items() for field in fields}
        declared={(dataset,field) for dataset,fields in scope_inputs['required_fields'].items() for field in fields}
        missing=sorted(authored-declared)
        template_scope={'missing_declared_required_fields':[{'dataset':d,'field':f} for d,f in missing],
            'unresolved_static_dependencies':template['unresolved'],
            'source_binding_count':len(template['bindings']),
            'business_equivalence_proven':False}
        if missing or template['unresolved']:
            scope['scope_complete']=False
            scope['source_template_discrepancy']='actual_source_dependencies_missing_or_unresolved'
        declared_reference=json.loads(scope_raw)['reference_fields']
        if 'execution_runtime_file' in case:pinned(case,'execution_runtime')
        execution_contract=None
        if 'execution_contract_file' in case:
            _,execution_raw=pinned(case,'execution_contract');execution_contract=json.loads(execution_raw)
            if execution_contract.get('reference_cpt_sha256')!=case['reference_cpt_sha256']:
                raise ValueError('Execution contract binds another reference CPT')
        control,_=pinned(case,'control_job');baseline,_=pinned(case,'baseline_job')
        baseline_audit=audit_baseline_preservation(control,baseline)
        parameters=sorted({p for d in source_report.datasets for p in d.parameters})
        parameterless=not parameters and bool(source_report.datasets) and not source_report.warnings
        if parameterless and any(d.kind!='sql' for d in source_report.datasets):parameterless=False
        reference_sha=case['reference_cpt_sha256'];scenarios=[];checks=[]
        scenario_ids=[s['id'] for s in case['scenarios']]
        if len(scenario_ids)!=len(set(scenario_ids)):
            raise ValueError('Unique scenario identities required within each case')
        bindings_complete=True;context_consistent=True;target_id=None
        for scenario in case['scenarios']:
            _,data=pinned(scenario,'reference');receipt=json.loads(data)
            _,data=pinned(scenario,'reference_after');after=json.loads(data)
            if any(r.get('cpt_sha256')!=reference_sha for r in [receipt,after]):
                raise ValueError('Reference receipt belongs to another benchmark artifact')
            if execution_contract is not None:
                from .registered_broker import bind_compiled_parameters
                for r in [receipt,after]:
                    for spec in scenario['views']:
                        expected=execution_contract['resources'][spec['id']].get('reference_preconditions')
                        plans=prepare_reference_preconditions(expected,lambda q:{})
                        measured=r.get('execution_provenance',{}).get(spec['id'],{}).get('reference_preconditions',{})
                        for phase in ['before','after']:
                            observations=measured.get(phase,[])
                            if (len(observations)!=len(plans) or any(
                                    actual.get('id')!=rule['id'] or actual.get('query_sha256')!=rule['query_sha256']
                                    or actual.get('phase')!=phase or actual.get('passed') is not True
                                    or not zero_violation_table(actual.get('observed'))
                                    or actual.get('bound_query_sha256')!=hashlib.sha256(
                                        bind_compiled_parameters(rule['query'],r['context']['parameters']).encode()).hexdigest()
                                    for actual,rule in zip(observations,plans))):
                                raise ValueError('Reference precondition evidence missing or inconsistent')
            observed=receipt.get('context',{}).get('parameters')
            binding_matches=isinstance(observed,dict) and set(observed)==set(parameters)
            bindings_complete &= binding_matches
            observed_target=receipt.get('context',{}).get('target_id')
            if target_id is None:target_id=observed_target
            context_consistent &= bool(observed_target) and observed_target==target_id
            actual_reference={name:[column['name'] for column in table['columns']]
                              for name,table in receipt.get('views',{}).items()}
            if ({k:set(v) for k,v in actual_reference.items()} !=
                    {k:set(v) for k,v in declared_reference.items()}):
                scope['scope_complete']=False
                scope['receipt_scope_discrepancy']='registered_reference_inventory_differs_from_actual_receipt'
            views=scenario['views'];limit=scenario.get('max_rows',5000)
            if {v['id'] for v in views} != set(declared_reference):
                scope['scope_complete']=False
                scope['receipt_scope_discrepancy']='not_all_registered_reference_views_are_checked'
            controls=check_reference_controls(receipt,views=views,max_rows=limit)
            stability=compare_receipts(receipt,after,reference_sha=reference_sha,candidate_sha=reference_sha,
                context=receipt['context'],views=[{**v,'allow_empty':True,
                    'empty_reason':'reference repeatability only; never correctness evidence'} for v in views],max_rows=limit)
            same=stability.get('state')=='passed' and stability.get('score')==100
            if receipt['context']['parameters']:parameterless=False
            fingerprint=parameter_fingerprint(receipt['context'],parameter_names=parameters) if binding_matches else None
            scenarios.append({'id':scenario['id'],'parameter_fingerprint':fingerprint,
                'positive_rows':controls['positive_rows'],'controls_passed':controls['passed'],
                'reference_stable':same})
            checks.append({'scenario_id':scenario['id'],'controls':controls,
                'source_parameters':parameters,'observed_parameters':sorted(observed) if isinstance(observed,dict) else None,
                'source_bindings_match':binding_matches,'target_id':observed_target,
                'reference_stability':'stable_observed_relations' if same else 'unverified_or_unstable',
                'transactional_snapshot_claimed':False})
        # No review metadata is manufactured from a query that happens to run.
        semantics=False;semantic_audit={'record_valid':False,'all_rules_supported':False,
            'errors':['independent_pinned_rule_review_missing']}
        if 'semantic_review_file' in case:
            review_path,review_raw=pinned(case,'semantic_review');review=json.loads(review_raw)
            semantic_audit=audit_semantic_review(review,base_dir=review_path.parent,
                source_sha256=source_report.sha256,reference_sha256=reference_sha,
                required_rule_ids=case.get('required_semantic_rule_ids'))
            semantics=semantic_audit['all_rules_supported']
        chain_contract={}
        if 'migration_chain_file' in case:
            chain_path,chain_raw=pinned(case,'migration_chain');chain_contract=json.loads(chain_raw)
            chain_base=chain_path.parent
        else:
            chain_base=job_path.parent
        chain_audit=audit_migration_chains(chain_contract,base_dir=chain_base,
            source_sha256=source_report.sha256,reference_sha256=reference_sha,
            source_datasets=[d.name for d in source_report.datasets],
            target_datasets=[d.name for d in reference_report.datasets],
            required_fields=scope_inputs['required_fields'],reference_fields=declared_reference)
        facts={'case_id':case['case_id'],'family_id':case['family_id'],'scope_complete':scope['scope_complete'],
            'migration_chain_contract_complete':chain_audit['contract_complete'],
            'scenario_bindings_complete':bindings_complete,'case_context_consistent':context_consistent,
            'baseline_preserved':baseline_audit['preserved'],'reference_semantics_reviewed':semantics,
            'parameterless_source_verified':parameterless,'scenarios':scenarios}
        cases.append(facts);records.append({'case_id':case['case_id'],'source_parameters':parameters,
            'scope_audit':scope,'baseline_audit':baseline_audit,'scenario_controls':checks,
            'migration_chain_audit':chain_audit,'source_template_scope':template_scope,
            'semantic_review_audit':semantic_audit})
    report=assess_benchmark_readiness(cases,minimum_positive_scenarios=job.get('minimum_positive_scenarios',2))
    report.update(model_calls=0,database_calls=0,checks=records,
        job_sha256=hashlib.sha256(raw).hexdigest(),original_artifacts_modified=False)
    lines=['# Benchmark validity','',f"Technical ready: {report['technical_ready']}",
        f"Ready for business-accuracy claims: {report['ready_for_claimed_business_accuracy']}",
        f"Cases: {report['case_count']}; business families: {report['family_count']}",'',
        'Candidate scores are not used to select cases. Controls are synthetic scorer checks, not new enterprise experiments.','',
        '|Case|Family|Distinct positive scenarios|Coverage policy|Blockers|','|---|---|---:|---|---|']
    for row in report['cases']:
        lines.append(f"|{row['case_id']}|{row['family_id']}|{row['distinct_positive_scenarios']}|{row['coverage_policy']}|{', '.join(row['blockers']) or 'none'}|")
    output.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.benchmark-validity-',dir=output.parent) as temp:
        stage=Path(temp)/'ready';stage.mkdir()
        (stage/'report.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
        (stage/'report.md').write_text('\n'.join(lines)+'\n',encoding='utf-8')
        (stage/'job.json').write_bytes(raw)
        if output.exists():raise FileExistsError('Validity output appeared during checks')
        stage.rename(output)
    return report
