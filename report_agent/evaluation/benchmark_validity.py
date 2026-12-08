"""Benchmark readiness and synthetic scorer controls, never business approval."""
from copy import deepcopy
import hashlib
import json

from .result_equivalence import compare_receipts, _table


def check_reference_controls(reference, *, views, max_rows=5000):
    """Check scorer sensitivity on copies; do not execute or persist fake receipts.

    These are explicitly synthetic negative controls, not model generations or
    alternate enterprise query results. Only the real receipt is the evidence.
    """
    report={'control_version':'reference-controls-v1','self_equivalence':False,
        'negative_controls':[],'positive_rows':0,'passed':False,'database_calls':0,
        'model_calls':0,'synthetic_scoring_controls':True,'business_validated':False}
    try:
        sha=reference['cpt_sha256'];context=reference['context']
        original=deepcopy(reference)
        # Materialize only within the declared budget, preserving multiplicities.
        for table in original.get('views',{}).values():
            schema,rows=_table(table,max_rows)
            if isinstance(rows,list):continue
            size=sum(rows.values())
            if size>max_rows:raise ValueError('Synthetic control materialization budget exceeded')
            raw=table['rows'];weights=table['row_multiplicities']
            table['rows']=[deepcopy(row) for row,count in zip(raw,weights) for _ in range(count)]
            table.pop('row_multiplicities');table.pop('complete_relation',None)
        identity=compare_receipts(original,original,reference_sha=sha,candidate_sha=sha,
            context=context,views=views,max_rows=max_rows)
        report['self_equivalence']=identity.get('state')=='passed' and identity.get('score')==100
        if not report['self_equivalence']:
            report['reason']='reference_self_comparison_unavailable';return report
        for spec in views:
            dataset=spec['id'];table=original.get('views',{}).get(dataset)
            if not table or not table['rows']:continue
            report['positive_rows']+=len(table['rows'])
            mutations=[]
            for kind in ['drop_row','duplicate_row','change_value','drop_column']:
                mutant=deepcopy(original);mutant['cpt_sha256']='synthetic-negative-control'
                target=mutant['views'][dataset]
                if kind=='drop_row':target['rows'].pop()
                elif kind=='duplicate_row':target['rows'].append(deepcopy(target['rows'][0]))
                elif kind=='drop_column':
                    if len(target['columns'])==1:
                        # Removing the only output also removes this dataset;
                        # a zero-column table would be an invalid test fixture.
                        mutant['views'].pop(dataset)
                    else:
                        target['columns'].pop()
                        for row in target['rows']:row.pop()
                else:
                    # Valid typed replacement: NULL is distinct from every value.
                    value=target['rows'][0][0];typ=target['columns'][0]['type']
                    defaults={'text':'synthetic-control','integer':'1','decimal':'1',
                        'boolean':True,'date':'2001-01-01','datetime':'2001-01-01T00:00:00','binary':'AA'}
                    target['rows'][0][0]=None if value is not None else defaults[typ]
                mutations.append((kind,mutant))
            for kind,mutant in mutations:
                try:
                    measured=compare_receipts(original,mutant,reference_sha=sha,
                        candidate_sha='synthetic-negative-control',context=context,views=views,
                        max_rows=max_rows+1)
                    detected=measured.get('state')=='failed' and measured.get('score')!=100
                    report['negative_controls'].append({'dataset':dataset,'kind':kind,'detected':detected,
                        'comparison_state':measured.get('state'),'score':measured.get('score')})
                except (ValueError,KeyError,TypeError) as error:
                    # A malformed control is not proof that result mismatch was detected.
                    report['negative_controls'].append({'dataset':dataset,'kind':kind,'detected':False,
                        'error_type':type(error).__name__})
        changed=deepcopy(original);changed['context']={**context,'target_id':str(context['target_id'])+'-other'}
        mismatch=compare_receipts(original,changed,reference_sha=sha,candidate_sha=sha,
            context=context,views=views,max_rows=max_rows)
        report['negative_controls'].append({'kind':'wrong_context','detected':
            mismatch.get('state')=='not_comparable' and mismatch.get('score') is None,
            'comparison_state':mismatch.get('state'),'score':mismatch.get('score')})
        report['passed']=(report['positive_rows']>0 and report['self_equivalence']
            and all(c['detected'] for c in report['negative_controls']))
        if not report['positive_rows']:report['reason']='empty_only_is_not_benchmark_evidence'
    except (ValueError,KeyError,TypeError,AttributeError) as error:
        report.update(reason='reference_control_validation_failed',error_type=type(error).__name__)
    return report


def assess_benchmark_readiness(cases, *, minimum_positive_scenarios=2):
    if (not isinstance(cases,list) or not cases or type(minimum_positive_scenarios) is not int
            or minimum_positive_scenarios<2):
        raise ValueError('Cases and at least two distinct positive scenarios required')
    seen=set();records=[];families=set()
    for case in cases:
        cid=case.get('case_id');family=case.get('family_id')
        if not isinstance(cid,str) or not cid or cid in seen or not isinstance(family,str) or not family:
            raise ValueError('Unique case and explicit family identities required')
        seen.add(cid);families.add(family);blockers=[]
        for key,reason in [('scope_complete','field_scope_incomplete'),
                           ('baseline_preserved','normal_baseline_not_preserved')]:
            if case.get(key) is not True:blockers.append(reason)
        if case.get('scenario_bindings_complete',True) is not True:
            blockers.append('source_parameter_bindings_incomplete_or_extra')
        if case.get('case_context_consistent',True) is not True:
            blockers.append('inconsistent_target_identity')
        scenarios=case.get('scenarios',[]);distinct=set()
        for scenario in scenarios:
            if scenario.get('controls_passed') is not True:blockers.append('reference_controls_failed_or_unchecked')
            if scenario.get('reference_stable') is not True:blockers.append('reference_stability_unverified')
            if (type(scenario.get('positive_rows')) is int and scenario['positive_rows']>0
                    and scenario.get('controls_passed') is True
                    and scenario.get('reference_stable') is True
                    and isinstance(scenario.get('parameter_fingerprint'),str) and scenario['parameter_fingerprint']):
                distinct.add(scenario['parameter_fingerprint'])
        fixed=case.get('parameterless_source_verified') is True
        minimum=1 if fixed else minimum_positive_scenarios
        if len(distinct)<minimum:blockers.append('insufficient_distinct_positive_scenarios')
        business_blockers=[]
        if case.get('reference_semantics_reviewed') is not True:
            business_blockers.append('reference_semantics_unverified')
        if case.get('migration_chain_contract_complete') is not True:
            business_blockers.append('migration_chain_alignment_unverified')
        records.append({'case_id':cid,'family_id':family,'blockers':sorted(set(blockers)),
            'business_blockers':business_blockers,
            'distinct_positive_scenarios':len(distinct),'technical_ready':not blockers,
            'coverage_policy':'verified_parameterless_fixed_query' if fixed else 'multiple_distinct_parameters',
            'reference_semantics_reviewed':case.get('reference_semantics_reviewed') is True})
    technical=all(c['technical_ready'] for c in records)
    return {'readiness_version':'benchmark-readiness-v3','parameter_coverage_version':'source-parameter-values-v2',
        'cases':records,'case_count':len(cases),
        'family_count':len(families),'technical_ready':technical,
        'ready_for_claimed_business_accuracy':technical and all(not c['business_blockers'] for c in records),
        'heldout_generalization_established':False,'candidate_scores_used_for_selection':False,
        'ready_case_ids':[c['case_id'] for c in records if c['technical_ready']],
        'business_approved':False}


def parameter_fingerprint(context, *, parameter_names=None):
    """Different read timestamps/data versions do not create parameter coverage."""
    if not isinstance(context,dict) or not isinstance(context.get('parameters'),dict) or not context.get('target_id'):
        raise ValueError('Target identity and explicit parameter bindings required')
    parameters=context['parameters']
    if parameter_names is not None:
        if (not isinstance(parameter_names,(list,tuple)) or
                any(not isinstance(n,str) or not n for n in parameter_names) or
                len(parameter_names)!=len(set(parameter_names)) or
                any(n not in parameters for n in parameter_names)):
            raise ValueError('Every declared source parameter must be bound')
        parameters={name:parameters[name] for name in parameter_names}
    scenario={'parameters':parameters}
    return hashlib.sha256(json.dumps(scenario,ensure_ascii=False,sort_keys=True).encode()).hexdigest()
