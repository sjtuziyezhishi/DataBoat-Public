"""Keep the workbook deliverable when a model dataset is unavailable.

Empty pending queries are framework artifacts, never generated business facts.
This module does not execute SQL, scripts or a FineReport template.
"""
import hashlib
import json
from pathlib import Path

import sqlglot
from sqlglot import exp

from .finereport_parameters import compile_finereport_query
from .original_migration import build_original_migration


def recover_safe_rejected_sql(error, schema_refs, job):
    """Retain only output-contract rejections that independently pass safety.

    This is an auditable delivery policy, not a change to stage acceptance or a
    retrospective generation success. Identity/decode/provenance errors are not
    eligible; SQL is rechecked against the same visible physical evidence.
    """
    from report_agent.agents.base import RetryableGenerationError
    if not isinstance(error, RetryableGenerationError): return None
    message = getattr(error, 'validation_error', '')
    prefixes = ('missing source output columns:', 'unexpected source output columns:',
                'unable to derive outer SELECT output contract',
                'unable to expand physical source SELECT star without source schema')
    if not message.startswith(prefixes): return None
    artifact = getattr(error, 'last_rejected_artifact', None) or getattr(error, 'artifact', None)
    sql_candidate = getattr(artifact, 'sql_candidate', artifact)
    sql = getattr(sql_candidate, 'sql', None)
    if not isinstance(sql, str): return None
    try:
        compile_finereport_query(sql, schema_refs, job['max_rows'], parameter_types=job.get('parameter_types'),query_scope_mode=job.get('query_scope_mode','bounded_query_v1'))
    except Exception: return None
    return sql


def _pending_columns(dataset, audit, contract):
    if contract.get('template_output_scope') is not None:
        from .template_output_scope import required_output_columns
        return list(required_output_columns(contract))
    names = list(contract.get('columns', []))
    if not names:
        # Use the same static source closure as generation, including derived
        # relation/CTE stars. Unknown physical stars still have no guessed schema.
        from report_agent.orchestration.codex_factory import _output_columns
        try:
            names = list(_output_columns(dataset.source_sql, preserve_case=True))
        except (ValueError, sqlglot.errors.SqlglotError): pass
    if not names:
        try:
            trees = sqlglot.parse(dataset.source_sql, read='tsql')
            if len(trees) == 1 and isinstance(trees[0], exp.Select):
                names = [e.alias_or_name for e in trees[0].expressions
                         if not e.is_star and e.alias_or_name and e.alias_or_name != '*']
        except sqlglot.errors.SqlglotError: pass
    names += [r['column_name'] for r in audit['field_references'] if r['name'] == dataset.name]
    return list(dict.fromkeys(names))


def complete_pending_interface(sql, required_names, max_rows, *, query_scope_mode='bounded_query_v1'):
    """Keep all model rows/expressions; add explicitly pending NULL outputs.

    No guessed physical column or business value enters the query. This is an
    interface completion by the framework, recorded separately from model SQL.
    """
    from report_agent.execution.function_policy import validate_charindex_arity
    validate_charindex_arity(sql)
    tree=sqlglot.parse_one(sql,read='tsql')
    if not isinstance(tree,exp.Select): raise ValueError('Pending interface requires SELECT')
    actual=[e.alias_or_name for e in tree.expressions]
    if any(not name or name=='*' for name in actual) or len({n.casefold() for n in actual})!=len(actual):
        raise ValueError('Ambiguous model output interface')
    canonical={n.casefold():n for n in required_names}
    missing=[n for n in required_names if n.casefold() not in {a.casefold() for a in actual}]
    renamed=[{'from':a,'to':canonical[a.casefold()]} for a in actual
             if a.casefold() in canonical and a!=canonical[a.casefold()]]
    if not missing and not renamed:return sql,[],[]
    from report_agent.execution.report_query_scope import check_scope_mode,REPORT_SCOPE_MODE
    check_scope_mode(query_scope_mode)
    if query_scope_mode==REPORT_SCOPE_MODE:
        projection=[]
        for expression,name in zip(tree.expressions,actual):
            value=expression.this.copy() if isinstance(expression,exp.Alias) else expression.copy()
            projection.append(exp.alias_(value,canonical.get(name.casefold(),name),quoted=True))
        projection += [exp.alias_(sqlglot.parse_one('CAST(NULL AS nvarchar(max))',read='tsql'),name,quoted=True) for name in missing]
        tree.set('expressions',projection)
        alias_renames={item['from']:item['to'] for item in renamed}
        order=tree.args.get('order')
        for ordered in order.expressions if order is not None else ():
            column=ordered.this
            if isinstance(column,exp.Column) and not column.table and not column.db and not column.catalog and column.name in alias_renames:
                column.this.set('this',alias_renames[column.name])
        return tree.sql(dialect='tsql'),missing,renamed
    quote=lambda name:'['+name.replace(']',']]')+']'
    projection=["report_values."+quote(a)+" AS "+quote(canonical.get(a.casefold(),a)) for a in actual]
    projection+=['CAST(NULL AS nvarchar(max)) AS '+quote(n) for n in missing]
    inner=tree.copy();with_clause=inner.args.pop('with_',None)
    outer=sqlglot.parse_one('SELECT TOP ('+str(max_rows)+') '+', '.join(projection)+' FROM ('+
                           inner.sql(dialect='tsql').rstrip(';')+') AS report_values',read='tsql')
    if with_clause:outer.set('with_',with_clause)
    return outer.sql(dialect='tsql'),missing,renamed


def _delivery_notice(states, technical_tasks):
    """Describe retained SQL separately from actual zero-row placeholders."""
    parts = []
    placeholders = sum(s.get('placeholder_query') is True for s in states)
    if placeholders:
        parts.append(f"{placeholders} dataset{'s use' if placeholders != 1 else ' uses'} zero-row placeholder queries")
    for state, singular, plural in (
        ('generated_with_pending_evidence', 'has generated SQL with pending evidence',
         'have generated SQL with pending evidence'),
        ('model_candidate_pending_review', 'retains SQL pending output-contract review',
         'retain SQL pending output-contract review'),
        ('generated_not_business_approved', 'has generated SQL', 'have generated SQL'),
    ):
        count = sum(s['state'] == state and not s.get('placeholder_query') for s in states)
        if count:
            parts.append(f"{count} dataset{'s' if count != 1 else ''} {singular if count == 1 else plural}; "
                         'query execution and business evidence remain unverified')
    if not states:
        parts.append('Static template preserved')
    if technical_tasks:
        count = len(technical_tasks)
        parts.append(f"{count} technical task{'s remain' if count != 1 else ' remains'} pending")
    return '. '.join(parts + ['Business approval has not been granted.'])


def deliver_partial_report(raw, datasets, audit, items, contracts, job, output, schema_refs):
    """Return a complete template and a per-dataset implementation manifest."""
    from report_agent.ingestion.finereport_xml import parse_finereport_xml
    output = Path(output); queries = {}; states = []; pending_connections = set(); retained_queries = {}
    root = parse_finereport_xml(raw)
    from .scoped_queries import query_scopes, deliver_nested_pending
    from report_agent.migration.cpt_case import SourceDatasetEvidence
    source_inventory = query_scopes(raw)
    top_scopes = [r for r in source_inventory if r['top_level']]
    supplied = {d.dataset_id: d for d in datasets}
    # A wrapper's parser metadata may inherit descendant SQL. Only a direct
    # Query at an inventoried top-level owner is a top-level implementation.
    datasets = [supplied.get(r['source_dataset_id']) or SourceDatasetEvidence(
        r['source_dataset_id'], r['owner_name'], 'sql', r['source_sql'],
        r['source_sql_sha256'], (), ()) for r in top_scopes]
    technical_tasks = list(job.get('delivery_technical_tasks', []))
    technical_tasks.extend({'kind': 'unresolved_template_reference', 'name': name,
        'owner': 'framework_manager', 'requires_company_answer': False,
        'action': 'Investigate exact template reference scope; preserve original binding; do not guess a dataset'}
        for name in audit.get('unresolved_reference_names', []))
    named_connections = {node.get('name') for node in root.findall('./TableDataMap/TableData')
        if node.find("./Connection[@class='com.fr.data.impl.NameDatabaseConnection']/DatabaseName") is not None}
    for dataset in datasets:
        item = items.get(dataset.dataset_id, {}); query = None;pending_fields=[];renamed=[]
        if item.get('state') == 'generated' or item.get('safe_rejected_sql'):
            try:
                sql=item.get('safe_rejected_sql') or item['sql']
                if item.get('safe_rejected_sql'):
                    sql,pending_fields,renamed=complete_pending_interface(sql,_pending_columns(dataset,audit,contracts.get(dataset.name,{})),job['max_rows'],query_scope_mode=job.get('query_scope_mode','bounded_query_v1'))
                query = compile_finereport_query(sql, schema_refs, job['max_rows'],
                                                parameter_types=job.get('parameter_types'),query_scope_mode=job.get('query_scope_mode','bounded_query_v1'),
                                                namespace_bindings=item.get('physical_namespace_bindings'))
            except Exception as error:
                reason = 'query_compilation_failed:' + type(error).__name__
        else: reason = 'generation_unavailable:' + item.get('error_type', 'not_attempted')
        if dataset.name not in named_connections:
            pending_connections.add(dataset.name)
            if item.get('sql') or item.get('safe_rejected_sql'):
                retained_queries[dataset.dataset_id] = {
                    'sql': item.get('safe_rejected_sql') or item['sql'],
                    'source_state': item.get('state'), 'read_only_compilation_verified': query is not None,
                    'execution_verified': False, 'business_approved': False,
                    'scope': 'compiled_candidate' if query is not None else 'raw_unverified_candidate',
                    'retention_reason': 'connection_migration_unverified'}
            query = None
            reason = 'connection_migration_unverified'
        if query is None:
            names = _pending_columns(dataset, audit, contracts.get(dataset.name, {}))
            known = bool(names)
            names = names or ['__pending_review__']
            quote = lambda name: '[' + name.replace(']', ']]') + ']'
            # No business rows, no old source query and no fabricated zero values.
            query = 'SELECT TOP (' + str(job['max_rows']) + ') ' + ', '.join(
                'CAST(NULL AS nvarchar(max)) AS ' + quote(name) for name in names) + ' WHERE 1 = 0'
            states.append({'dataset_id': dataset.dataset_id, 'name': dataset.name,
                           'state': 'pending_implementation', 'owner': 'framework_manager',
                           'reason': reason, 'output_fields': names if known else [],
                           'field_contract_complete': bool(contracts.get(dataset.name)),
                           'placeholder_query': True, 'business_approved': False,
                           'requires_company_answer': False})
        elif item.get('safe_rejected_sql'):
            states.append({'dataset_id': dataset.dataset_id, 'name': dataset.name,
                           'state': 'model_candidate_pending_review', 'placeholder_query': False,
                           'pending_output_fields': pending_fields, 'renamed_output_fields': renamed,
                           'interface_completion': 'framework; original model SQL retained in checkpoint',
                           'reason': 'output_contract_unverified', 'owner': 'framework_manager',
                           'requires_company_answer': False, 'business_approved': False})
        else:
            states.append({'dataset_id': dataset.dataset_id, 'name': dataset.name,
                           'state': 'generated_not_business_approved', 'placeholder_query': False,
                           'business_approved': False})
        feedback=item.get('evidence_feedback',{})
        if feedback:
            states[-1]['evidence_feedback']={'attempt_count':len(feedback.get('attempts',())),
                'revision_count':len(feedback.get('revisions',())),
                'pending_conditions':(feedback.get('pending_gap_decision') or feedback.get('last_gap_decision') or {}).get('conditions',[]),
                'revision_pending':[r.get('pending',[]) for r in feedback.get('revisions',())],
                'scope':'model-reported gaps and measured source-only followup; not business approval'}
            if states[-1]['state']=='generated_not_business_approved' and (states[-1]['evidence_feedback']['pending_conditions'] or any(states[-1]['evidence_feedback']['revision_pending'])):
                states[-1]['state']='generated_with_pending_evidence'
                states[-1]['owner']='framework_manager'
                states[-1]['requires_company_answer']=False
        queries[dataset.name] = query
    candidate = build_original_migration(raw, queries, {name: job['target_connection'] for name in queries},
                                         pending_connection_names=pending_connections)
    candidate, nested = deliver_nested_pending(raw, candidate, job['max_rows'])
    for row in nested:
        states.append({k: v for k, v in row.items() if k not in {'source_sql', 'source_query_xml'}})
        item = items.get(row['source_dataset_id'], {})
        if item.get('sql') or item.get('safe_rejected_sql'):
            sql = item.get('safe_rejected_sql') or item['sql']
            try:
                compile_finereport_query(sql, schema_refs, job['max_rows'], parameter_types=job.get('parameter_types'),query_scope_mode=job.get('query_scope_mode','bounded_query_v1'))
                compiled = True
            except Exception:
                compiled = False
            retained_queries[row['scope_id']] = {
                'sql': sql, 'query_path': row['query_path'], 'owner_path': row['owner_path'],
                'source_state': item.get('state'), 'read_only_compilation_verified': compiled,
                'execution_verified': False, 'business_approved': False,
                'scope': 'compiled_candidate' if compiled else 'raw_unverified_candidate',
                'retention_reason': 'nested_query_migration_unimplemented'}
    revision = hashlib.sha256(candidate + json.dumps(
        {'states': states, 'retained_queries': retained_queries, 'nested': nested,
         'source_sha256': hashlib.sha256(raw).hexdigest(), 'technical_tasks': technical_tasks}, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    revision_dir = output / 'delivery-revisions' / revision
    revision_dir.mkdir(parents=True, exist_ok=True)
    path = revision_dir / 'delivery.cpt'
    if path.exists() and path.read_bytes() != candidate: raise ValueError('Delivery revision fingerprint conflict')
    if not path.exists(): path.write_bytes(candidate)
    source_audit = revision_dir / 'source-query-inventory.json'
    if source_inventory:
        source_audit.write_text(json.dumps({'source_sha256': hashlib.sha256(raw).hexdigest(),
                                           'queries': source_inventory}, ensure_ascii=False, indent=2), encoding='utf8')
    nested_audit = revision_dir / 'nested-source-queries.json'
    if nested:
        nested_audit.write_text(json.dumps({'source_sha256': hashlib.sha256(raw).hexdigest(),
                                          'queries': nested}, ensure_ascii=False, indent=2), encoding='utf8')
    retained = revision_dir / 'pending-candidate-queries.json'
    if retained_queries:
        retained.write_text(json.dumps(retained_queries, ensure_ascii=False, indent=2), encoding='utf8')
    # Compatibility copy remains the first delivery. Current callers must use
    # delivery_file from the result/manifest; resume never overwrites old CPTs.
    first = output / 'delivery.cpt'
    if not first.exists(): first.write_bytes(candidate)
    pending = [s for s in states if s['state'] != 'generated_not_business_approved']
    manifest = {'source_sha256': hashlib.sha256(raw).hexdigest(),
                'delivery_sha256': hashlib.sha256(candidate).hexdigest(),
                'delivery_file': str(path), 'delivery_revision': revision,
                'datasets': states, 'pending_dataset_ids': [s['dataset_id'] for s in pending],
                'report_delivered': True, 'delivery_state': 'partial_with_pending' if pending or technical_tasks else 'all_queries_generated' if source_inventory else 'static_template_preserved',
                'template_preserved': True, 'all_business_data_implemented': bool(source_inventory) and not pending and not technical_tasks,
                'static_template_preserved': not source_inventory, 'sql_migration_required': bool(source_inventory),
                'technical_tasks': technical_tasks,
                'unresolved_reference_names': audit.get('unresolved_reference_names', []),
                'pending_connection_names': sorted(pending_connections),
                'source_query_inventory_file': str(source_audit) if source_inventory else None,
                'pending_nested_query_count': len(nested),
                'nested_source_queries_file': str(nested_audit) if nested else None,
                'retained_candidate_queries_file': str(retained) if retained_queries else None,
                'finereport_render_verified': False, 'human_approved': False,
                'notice': _delivery_notice(states, technical_tasks)}
    for name, value in [('delivery-status.json', manifest),
                        ('pending-review.json', {'datasets': pending, 'technical_tasks': technical_tasks,
                                                 'unresolved_reference_names': audit.get('unresolved_reference_names', []),
                                                 'human_approved': False})]:
        (output / name).write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf8')
        (revision_dir / name).write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf8')
    return {'report_delivered': True, 'delivery_file': str(path),
            'delivery_sha256': manifest['delivery_sha256'], 'delivery_state': manifest['delivery_state'],
            'pending_dataset_ids': manifest['pending_dataset_ids'],
            'all_business_data_implemented':manifest['all_business_data_implemented']}
