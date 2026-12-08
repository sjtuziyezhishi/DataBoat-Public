"""Summarize private catalog receipts without executing queries or models."""
import csv
import io
import json
import re
from pathlib import Path

from .result_job import read, write, digest
from .scorecard import build_scorecard


def summarize_catalog(summary):
    """Retain all scheduled cases, unknown denominators and partial usage."""
    cases = summary.get('cases')
    if not isinstance(cases, list) or not cases:
        raise ValueError('Nonempty catalog cases required')
    rows = []
    for item in cases:
        case = item.get('result', item)
        generation = case.get('generation') or {}
        evaluation = case.get('evaluation') or {}
        fields = evaluation.get('field_score') or case.get('field_score') or {}
        granular = evaluation.get('scorecard') or build_scorecard(evaluation)
        expected = fields.get('expected_fields')
        known = fields.get('known_expected_fields')
        measured = fields.get('evaluated_fields')
        correct = fields.get('correct_fields')
        for value in (expected, known, measured, correct):
            if value is not None and (type(value) is not int or value < 0):
                raise ValueError('Invalid field count')
        if known is None and expected is not None:
            known = expected
        if (expected is not None and known != expected or
                correct is not None and measured is not None and correct > measured or
                measured is not None and known is not None and measured > known):
            raise ValueError('Inconsistent field counts')
        reasons = []
        for view in evaluation.get('view_results', [evaluation]):
            if view.get('state') in {'passed', 'failed'}:
                continue
            failure = view.get('failure') or {}
            reasons.append({'view_id': view.get('view_id'), 'state': view.get('state'),
                            'reference_scope': view.get('reference_scope'),
                            'reason': view.get('reason') or (view.get('scope_discrepancy') or {}).get('reference_absence_reason'),
                            'failure_stage': view.get('failure_stage'),
                            'category': failure.get('broker_category', failure.get('category'))})
        rows.append({'case_id': item.get('case_id', case.get('case_id')),
                     'report_delivered': generation.get('report_delivered', bool(case.get('delivered_file'))),
                     'delivery_file': case.get('delivered_file', generation.get('delivery_file')),
                     'delivery_sha256': case.get('delivered_sha256', generation.get('delivery_sha256')),
                     'candidate_generated': generation.get('candidate_generated') is True,
                     'generation_state': case.get('generation_state'),
                     'evaluation_state': evaluation.get('state', 'unavailable'),
                     'correct_fields': correct, 'reference_fields': expected,
                     'known_reference_fields': known, 'evaluated_fields': measured,
                     'field_accuracy': evaluation.get('field_accuracy'),
                     'primary_metric': 'value_overlap_accuracy',
                     'primary_score': granular.get('value_overlap_accuracy'),
                     'value_overlap_accuracy': granular.get('value_overlap_accuracy'),
                     'keyed_cell_accuracy': granular.get('keyed_cell_accuracy'),
                     'matched_values': granular.get('matched_values'),
                     'compared_values': granular.get('compared_values'),
                     'measurement_coverage': fields.get('measurement_coverage'),
                     'generation_tokens': generation.get('generation_tokens'),
                     'preparation_tokens': generation.get('preparation_tokens'),
                     'usage_complete': generation.get('usage_complete') is True,
                     'human_approved': False,
                     'unavailable_views': reasons})
    ids = [r['case_id'] for r in rows]
    if any(not isinstance(key, str) or not re.fullmatch(r'[A-Za-z0-9_-]+', key) for key in ids) or len(set(ids)) != len(ids):
        raise ValueError('Unique case IDs required')
    scheduled = summary.get('scheduled_cases', len(rows))
    if type(scheduled) is not int or scheduled != len(rows):
        raise ValueError('Missing scheduled case receipts')
    complete = all(r['reference_fields'] is not None for r in rows)
    expected = sum(r['reference_fields'] for r in rows) if complete else None
    measured = sum(r['evaluated_fields'] or 0 for r in rows)
    known = sum(r['known_reference_fields'] or 0 for r in rows)
    correct = sum(r['correct_fields'] or 0 for r in rows)
    fully_measured = complete and all(r['evaluated_fields'] == r['reference_fields'] for r in rows)
    primary = [r['primary_score'] for r in rows if r['primary_score'] is not None]
    return {'state': 'no_reference_fields' if complete and expected == 0 else
                     'complete_measurement' if fully_measured else 'incomplete_measurement',
            'scheduled_cases': scheduled, 'delivered_cases': sum(r['report_delivered'] is True for r in rows),
            'primary_metric': 'value_overlap_accuracy',
            'primary_scored_cases': len(primary),
            'primary_evaluation_coverage': len(primary)/scheduled,
            'mean_primary_score': sum(primary)/scheduled if len(primary)==scheduled else None,
            'fully_generated_cases': sum(r['candidate_generated'] for r in rows),
            'correct_fields': correct, 'reference_fields': expected, 'known_reference_fields': known,
            'evaluated_fields': measured,
            'field_accuracy': 100 * correct / expected if fully_measured and expected else None,
            'measurement_coverage': measured / expected if expected else None,
            'known_generation_tokens': sum(r['generation_tokens'] or 0 for r in rows),
            'known_preparation_tokens': sum(r['preparation_tokens'] or 0 for r in rows),
            'usage_complete': all(r['usage_complete'] for r in rows),
            'human_approved': False, 'cases': rows}


def export_catalog_report(run, output):
    run = Path(run).resolve(); output = Path(output).resolve()
    summary = read(run / 'summary.json')
    if summary.get('phase') not in (None, 'complete'):
        raise ValueError('Wait for all generation/evaluation processes to terminate')
    report = summarize_catalog(summary)
    report['source_summary'] = str(run / 'summary.json')
    report['source_summary_sha256'] = digest(run / 'summary.json')
    report['report_code_sha256'] = digest(__file__)
    for row in report['cases']:
        if row['report_delivered'] is True:
            candidate = row['delivery_file']
            if not candidate or not row['delivery_sha256'] or digest(candidate) != row['delivery_sha256']:
                raise ValueError('Delivered CPT missing or fingerprint changed')
    report['field_difference_artifacts'] = [str(p) for p in sorted(run.rglob('field-differences.json'))]
    output.mkdir(parents=True, exist_ok=False, mode=0o700)
    reviews = output / 'reviews'; reviews.mkdir()
    for row in report['cases']:
        review = {'case_id': row['case_id'], 'delivery_file': row['delivery_file'],
                  'delivery_sha256': row['delivery_sha256'], 'candidate_generated': row['candidate_generated'],
                  'human_approved': False, 'datasets': [], 'technical_tasks': [],
                  'unavailable_views': row['unavailable_views'],
                  'notice': 'Delivery, implemented queries, measured correctness and approval are separate.'}
        manifest = Path(row['delivery_file']).parent / 'delivery-status.json' if row['delivery_file'] else None
        if manifest is not None and manifest.is_file():
            packet = read(manifest)
            if packet.get('delivery_sha256') != row['delivery_sha256']:
                raise ValueError('Delivery review manifest fingerprint mismatch')
            review.update({key: packet.get(key) for key in ['source_sha256', 'template_preserved',
                'delivery_state', 'pending_dataset_ids', 'pending_connection_names',
                'pending_nested_query_count', 'retained_candidate_queries_file',
                'nested_source_queries_file', 'technical_tasks']})
            review['datasets'] = packet.get('datasets', [])
        else:
            review['technical_tasks'] = [{'owner': 'framework_manager',
                'reason': 'delivery_interface_manifest_unavailable', 'requires_company_answer': False}]
        path = reviews / (row['case_id'] + '.json'); write(path, review)
        md = reviews / (row['case_id'] + '.md')
        md.write_text('# ' + row['case_id'] + ' review report\n\n' + review['notice'] + '\n\n'
            + 'Human approval: false. Unknowns below do not become approvals or zero-valued business data.\n\n'
            + '```json\n' + json.dumps(review, ensure_ascii=False, indent=2) + '\n```\n', encoding='utf-8')
        row['review_report'] = str(md)
    write(output / 'report.json', report)
    columns = ['case_id', 'primary_metric', 'primary_score', 'report_delivered', 'candidate_generated', 'correct_fields', 'reference_fields',
               'known_reference_fields', 'evaluated_fields', 'field_accuracy', 'measurement_coverage',
               'value_overlap_accuracy', 'keyed_cell_accuracy', 'matched_values', 'compared_values',
               'generation_tokens', 'preparation_tokens', 'usage_complete', 'evaluation_state']
    stream = io.StringIO(newline=''); writer = csv.DictWriter(stream, fieldnames=columns, extrasaction='ignore')
    writer.writeheader(); writer.writerows(report['cases'])
    (output / 'cases.csv').write_text(stream.getvalue(), encoding='utf-8-sig')
    def show(value):
        return 'unknown' if value is None else str(value)
    lines = ['# Catalog benchmark report', '',
             'Delivery, query implementation, measured correctness and human approval are separate.', '',
             '| Case | Delivered | All queries generated | Strict column score | Primary: value match % | Keyed cell % | Correct measured / reference fields | Known fields | Measured fields | Coverage | Known generation tokens |',
             '| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |']
    for row in report['cases']:
        key = row['case_id'].replace('|', '\\|').replace('\n', ' ')
        lines.append('| ' + ' | '.join([key, str(row['report_delivered']), str(row['candidate_generated']),
            'unscored' if row['field_accuracy'] is None else str(row['field_accuracy']) + '%',
            show(row['value_overlap_accuracy']), show(row['keyed_cell_accuracy']),
            show(row['correct_fields']) + ' / ' + show(row['reference_fields']), show(row['known_reference_fields']),
            show(row['evaluated_fields']), show(row['measurement_coverage']), show(row['generation_tokens'])]) + ' |')
    lines += ['', 'Primary macro-average (value match): ' + show(report['mean_primary_score']) + '.',
              'Strict whole-run field accuracy: ' + show(report['field_accuracy']) + '.',
              'Value overlap is partial evidence; without unique keys it does not verify record associations.',
              'Incomplete or empty-only measurements do not establish correctness. Unknown fields are not scored as zero.',
              'Token totals include recorded usage only; usage_complete=' + str(report['usage_complete']) + '.',
              'Per-field difference artifact paths and unavailable view reasons are retained in report.json.',
              'Each case has a separate reviews/<case-id>.md and JSON with pending fields and Manager tasks.',
              'This report does not grant business approval or certify native template rendering.', '']
    (output / 'report.md').write_text('\n'.join(lines), encoding='utf-8')
    return report
