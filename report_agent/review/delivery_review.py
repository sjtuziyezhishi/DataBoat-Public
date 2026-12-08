"""Publish scoped review summaries only when immutable receipts match delivery."""
from copy import deepcopy
import hashlib
import json
import xml.etree.ElementTree as ET

from .model_input import requirement_hash
from .reconcile import delivery_handoff


def summarize_current_review(state, ordinal, receipt, package, result, requirement):
    """Validate version bindings, not the truth of underlying business mappings.

    No SQL, aggregate amounts, raw rows, or free-form model prose are published.
    Actual human opinions remain in their separate persisted review store.
    """
    def require(condition, message):
        if not condition:
            raise ValueError(message)

    sources = [x for x in state['datasets'] if x['ordinal'] == ordinal]
    require(len(sources) == 1, 'unique current source required')
    source = sources[0]
    require(source['current_state'] == 'query_attached', 'current query required')
    require(requirement.get('dataset_id') == f'dataset-{ordinal:03d}', 'dataset mismatch')
    require(package['report_id'] == requirement['report_id'], 'report mismatch')
    unsigned = {k: v for k, v in package.items() if k != 'package_hash'}
    digest = hashlib.sha256(json.dumps(unsigned, ensure_ascii=False, sort_keys=True,
                                      separators=(',', ':')).encode()).hexdigest()
    require(digest == package['package_hash'] == result['package_hash'], 'package integrity mismatch')
    lineage = package['lineage_report']
    require(lineage.get('review_requirement_sha256') == requirement_hash(requirement),
            'original requirement mismatch')
    require(receipt['parent_cpt_sha256'] == state['candidate_sha256'] == lineage.get('parent_cpt_sha256'),
            'CPT version mismatch')
    require(receipt['source_template_sql_sha256'] == source['sql_sha256'], 'source SQL mismatch')
    require(receipt['compiled_sql_sha256'] == package['candidate_hash'], 'compiled SQL mismatch')
    execution = package['candidate_execution']
    require(execution['sql_sha256'] == package['candidate_hash'], 'execution SQL mismatch')
    require(receipt['status'] == execution['status'] == 'succeeded', 'successful execution required')
    require(receipt['truncated'] is False and execution['truncated'] is False,
            'untruncated execution required')
    require(receipt['database_modified'] is False, 'readonly receipt required')
    require(receipt['count_observation_consistent'] is True, 'complete count required')
    require(all(type(x) is int and x >= 0 for x in
                (receipt['row_count'], receipt['full_result_rows'], execution['row_count'])),
            'integer counts required')
    require(receipt['row_count'] == receipt['full_result_rows'] == execution['row_count'],
            'execution count mismatch')
    require(receipt['columns'] == execution['columns'], 'execution columns mismatch')
    require(len(set(receipt['columns'])) == len(receipt['columns']), 'unique output names required')
    require(bool(package['checks']), 'scoped checks required')
    checks = package['checks']
    ids = [x['check_id'] for x in checks]
    require(len(set(ids)) == len(ids), 'duplicate checks')
    evidence = result['review_evidence']
    require(evidence['report_id'] == package['report_id'], 'review report mismatch')
    require(evidence['verdict'] in {'pass', 'fail', 'needs_human'}, 'review verdict invalid')
    executions = [execution, *package['probe_executions']]
    execution_ids = {x['execution_id'] for x in executions}
    require(len(execution_ids) == len(executions), 'duplicate execution identities')
    require(set(evidence['execution_refs']) <= execution_ids, 'unknown review execution')
    require(all(set(x['execution_refs']) <= execution_ids for x in checks), 'unknown check execution')
    handoff = delivery_handoff(checks, execution, evidence['verdict'])
    require(result['delivery_handoff'] == handoff, 'handoff mismatch')
    gate = evidence['verdict'] if evidence['verdict'] in {'pass', 'fail'} else 'inconclusive'
    if handoff['status'] == 'repair_required':
        gate = 'fail'
    elif handoff['pending_check_ids'] and gate == 'pass':
        gate = 'inconclusive'
    require(result['review_agent_gate'] == gate, 'review gate mismatch')
    require(all(result.get(key) is False for key in
                ('candidate_sql_exposed', 'generation_context_exposed', 'database_accessed')),
            'independent model boundary required')
    require(result['human_decision'] == 'pending', 'human store must be consulted separately')
    return {
        'ordinal': ordinal, 'name': source['name'],
        'candidate_sha256': state['candidate_sha256'], 'source_sql_sha256': source['sql_sha256'],
        'package_hash': digest, 'observed_at': receipt['collected_at'],
        'rows': receipt['row_count'], 'field_count': len(receipt['columns']),
        'independent_probe_count': len(package['probe_executions']),
        'successful_probes': sum(x['status'] == 'succeeded' and x['truncated'] is False
                                 for x in package['probe_executions']),
        'gate': gate, 'handoff': handoff['status'],
        'passed_check_ids': deepcopy(handoff['passed_check_ids']),
        'pending_check_ids': deepcopy(handoff['pending_check_ids']),
        'failed_check_ids': deepcopy(handoff['failed_check_ids']),
        'human_approval': False, 'full_business_approval': False,
    }


def summarize_unchanged_source_review(state, ordinal, receipt, package, result,
                                      requirement, parent_state, parent_cpt, current_cpt):
    """Explicit source-only reuse; never rewrite old packages or imply new execution.

    Workbook bytes outside the dataset map must be identical. The selected source
    definition, including its connection and parameter configuration, must also be
    identical. Other sources may change. This does not approve their interactions,
    a page, current live data, or an entire workbook.
    """
    def require(condition, message):
        if not condition:
            raise ValueError(message)

    require(hashlib.sha256(parent_cpt).hexdigest() == parent_state['candidate_sha256'],
            'parent workbook fingerprint mismatch')
    require(hashlib.sha256(current_cpt).hexdigest() == state['candidate_sha256'],
            'current workbook fingerprint mismatch')

    def split_map(raw):
        require(raw.count(b'<TableDataMap') == 1 and raw.count(b'</TableDataMap>') == 1,
                'one dataset map required')
        a = raw.index(b'<TableDataMap')
        z = raw.index(b'</TableDataMap>', a) + len(b'</TableDataMap>')
        return raw[:a], raw[a:z], raw[z:]

    before = split_map(parent_cpt)
    after = split_map(current_cpt)
    require((before[0], before[2]) == (after[0], after[2]), 'report template changed')
    old_nodes = ET.fromstring(before[1]).findall('./TableData')
    new_nodes = ET.fromstring(after[1]).findall('./TableData')
    require(len(old_nodes) == len(new_nodes) and 0 < ordinal <= len(old_nodes),
            'source map identity mismatch')
    old = old_nodes[ordinal - 1]
    new = new_nodes[ordinal - 1]
    require(ET.tostring(old) == ET.tostring(new), 'selected source definition changed')
    sources = [x for x in state['datasets'] if x['ordinal'] == ordinal]
    require(len(sources) == 1, 'unique current source required')
    require(sources[0]['name'] == new.get('name'), 'current source name mismatch')
    sql = new.findtext('Query')
    require(sql is not None and hashlib.sha256(sql.encode()).hexdigest() == sources[0]['sql_sha256'],
            'current SQL does not match workbook')
    require(sources[0]['sql_sha256'] == receipt['source_template_sql_sha256'],
            'source SQL changed')
    summary = summarize_current_review(parent_state, ordinal, receipt, package, result, requirement)
    summary.update(candidate_sha256=state['candidate_sha256'],
                   reviewed_cpt_sha256=parent_state['candidate_sha256'], review_reused=True,
                   inheritance_scope='Identical source definition and report template; not a new execution or whole-workbook review',
                   source_definition_sha256=hashlib.sha256(ET.tostring(new)).hexdigest())
    return summary
