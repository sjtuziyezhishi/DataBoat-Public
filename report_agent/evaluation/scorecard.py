"""Proportional value credit plus independent strict correctness diagnostics."""


def build_scorecard(result):
    fields = result.get('field_metrics') or {}
    entries = [(view, field) for view in fields.get('views', [])
               for field in view.get('fields', [])]
    measured = [(v, f) for v, f in entries
                if f.get('state') in {'correct', 'incorrect', 'missing'}
                and type(f.get('matched_cells')) is int
                and type(f.get('expected_cells')) is int
                and 0 <= f['matched_cells'] <= f['expected_cells']]
    matches = sum(f['matched_cells'] for _, f in measured)
    count = sum(f['expected_cells'] for _, f in measured)
    observed = 100 * matches / count if count else None
    complete = (fields.get('expected_field_denominator_complete') is True
                and type(fields.get('expected_fields')) is int
                and fields['expected_fields'] > 0
                and fields.get('evaluated_fields') == fields['expected_fields']
                and len(entries) == len(measured) == fields['expected_fields'])
    keyed = complete and all(v.get('comparison_scope') == 'unique_business_key'
                             for v, _ in measured)
    return {
        'metric_version': 'benchmark-scorecard-v1',
        'strict_field_accuracy': result.get('field_accuracy'),
        'expected_fields': fields.get('expected_fields'),
        'evaluated_fields': fields.get('evaluated_fields'),
        'measurement_coverage': fields.get('evaluation_coverage'),
        'matched_values': matches if measured else None,
        'compared_values': count if measured else None,
        'value_overlap_accuracy': observed if complete else None,
        'observed_value_overlap_accuracy': observed,
        'keyed_cell_accuracy': observed if keyed else None,
        'association_policy': 'unique_business_key' if keyed else 'marginal_or_unavailable',
        'record_association_verified': result.get('score') == 100 and result.get('field_accuracy') == 100,
        'whole_relation_score': result.get('score'),
        'partial_score_is_not_whole_report_accuracy': True,
        'business_validated': False,
    }
