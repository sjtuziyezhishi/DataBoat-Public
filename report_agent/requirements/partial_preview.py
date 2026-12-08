"""Recover evidenced projections without changing the saved report or approval."""
from sqlglot import exp
from sqlglot.errors import SqlglotError

from .contracts import artifact_hash
from .generation import (
    _checked, _expression, _table, _validate_response, _validate_selected_columns, compile_query_contract, PLAN_SCHEMA,
)
from .technical_preview import definition_edges, join_issue
from .workflow import _load_checked, _write


def _draft_path(root, candidate):
    return root/'planning-drafts'/(candidate['sha256']+'.json')


def record_planning_draft(root, requirement, candidate, plan, *, exclusions=None):
    _checked(requirement, candidate)
    _validate_response(plan, PLAN_SCHEMA)
    record = {'candidate_sha256': candidate['sha256'], 'requirement_sha256': artifact_hash(requirement),
              'plan': plan, 'exclusions': exclusions or {}}
    path = _draft_path(root, candidate)
    if not path.exists():
        _write(path, {**record, 'sha256': artifact_hash(record)})


def load_planning_draft(root, requirement, candidate):
    requirement_sha=artifact_hash(requirement)
    path = _draft_path(root, candidate)
    if not path.is_file():
        contract=candidate.get('query_contract')
        if not contract:
            return None
        # A full proposal can compile yet have no verified relationship proof.
        # Bind recovery to its exact frozen plan, never to a first draft that a
        # model repair may have changed or to another version's saved choices.
        ignored={'sha256','query_contract','planning_pending','execution_resolution'}
        context={k:v for k,v in candidate.items() if k not in ignored}
        for pending in sorted(root.glob('planning-*.json')):
            if pending.name.endswith('.attempt.json'):
                continue
            proposal=_load_checked(pending)
            if (proposal.get('query_contract')!=contract or proposal.get('requirement_sha256')!=requirement_sha
                    or not proposal.get('plan_draft')):
                continue
            origin=_load_checked(root/'candidate-history'/(proposal['candidate_sha256']+'.json'))
            if {k:v for k,v in origin.items() if k not in ignored}!=context:
                continue
            record={'candidate_sha256':candidate['sha256'],'requirement_sha256':requirement_sha,
                    'plan':proposal['plan_draft'],'exclusions':{}}
            return {**record,'sha256':artifact_hash(record)}
        return None
    record=_load_checked(path)
    if (record['candidate_sha256'],record['requirement_sha256'])!=(candidate['sha256'],requirement_sha):
        raise ValueError('Planning draft input changed')
    return record


def omit_unproven_optional_joins(plan, candidate):
    """Keep the primary scope, even when a candidate's optional extension fails."""
    if (not plan['joins'] or plan['business_top'] is not None or plan['order_by']
            or plan['group_by'] or plan['distinct']):
        return plan, {}
    facts=candidate.get('technical_relationship_evidence',{}).get('relations',{})
    proven=definition_edges(facts)
    aliases={}
    retained=[]
    removed={}
    try:
        for item in (plan['source'], *plan['joins']):
            table=_table(item['table'],item['alias'])
            alias=table.alias_or_name.casefold()
            if alias in aliases or alias in removed:
                return plan, {}
            aliases[alias]=((table.db or 'dbo')+'.'+table.name).casefold()
            if item is plan['source']:
                continue
            issue=join_issue(_expression(item['on']),alias,aliases,proven)
            if not issue:
                retained.append(item)
            elif item['kind']=='LEFT':
                removed[alias]=issue
                del aliases[alias]
            else:
                return plan, {}
        # A removed alias cannot supply a predicate. Reject unqualified references
        # as well, because pruning could otherwise change their physical binding.
        for predicate in plan['predicates']:
            if any(column.table.casefold() not in aliases for column in _expression(predicate).find_all(exp.Column)):
                return plan, {}
    except (ValueError, SqlglotError):
        return plan, {}
    return ({**plan,'joins':retained}, removed) if removed else (plan, {})


def preview_available_fields(root, requirement, candidate, runtime, parameters, *, fetch=None, lookup_book=None):
    from .preview import preview_candidate

    def blocked(code, *, reason=None):
        return {'snapshot': None, 'code': code, 'reason': reason}

    record = load_planning_draft(root, requirement, candidate)
    if not record:
        return blocked('no_bound_plan')
    original = record['plan']
    if not original['source']['table']:
        return blocked('no_source_table')
    if original['group_by'] or original['distinct'] or requirement['metrics']:
        return blocked('grouped_result_unverified')
    scope = requirement['scope'].get('organization', {})
    if (scope.get('state') != 'confirmed' or not isinstance(scope.get('value'), str)
            or not scope['value'] or parameters.get('org') != scope['value']
            or parameters != candidate.get('parameter_values')):
        return blocked('organization_binding_missing')

    expected = [field['id'] for field in requirement['fields']]
    selected = candidate.get('selected_fields', {})
    ids = [item['field_id'] for item in original['projections']]
    if set(selected) != set(expected) or len(ids) != len(set(ids)) or not set(ids) <= set(expected):
        return blocked('projection_binding_invalid')
    from .organization_path import organization_filter, remove_unproven_organization_join
    original, failed_scope = remove_unproven_organization_join(original, candidate)
    original, removed = omit_unproven_optional_joins(original, candidate)
    removed.update(failed_scope)
    original,organization_path=organization_filter(original,candidate,runtime)
    if failed_scope and not organization_path:
        return blocked('technical_proof_missing',
                       reason=next(iter(failed_scope.values()))+'；未找到唯一可核验的替代组织路径')
    accepted = []
    field_issues=[]
    labels={field['id']:field['label'] for field in requirement['fields']}
    for item in original['projections']:
        field = item['field_id']
        if field in record['exclusions']:
            continue
        try:
            column=_expression(item['expression'], allow_aggregate=True)
            if not isinstance(column, exp.Column):
                continue
            alias=column.table.casefold()
            if removed and (not alias or alias in removed):
                message=removed.get(alias,'取数来源未绑定明确的表别名')
                field_issues.append({'field_id':field,'severity':'error',
                    'message':labels[field]+'（'+selected[field].removeprefix('schema:u9:column:')+'）：'+message+'。'})
                continue
            _validate_selected_columns(candidate, {**original, 'projections': [item]}, runtime,
                                       resolved_columns={field: selected[field]})
        except (ValueError, SqlglotError):
            continue
        accepted.append(item)
    if not accepted:
        return blocked('no_verified_projections')

    available = {item['field_id'] for item in accepted}
    # The reduced artifacts are private to this sample. The report retains its
    # original field choices, pending checks, candidate hash and approvals.
    reduced = {key: value for key, value in requirement.items() if key != 'sha256'}
    reduced['fields'] = [field for field in requirement['fields'] if field['id'] in available]
    origin = {**candidate, 'requirement_sha256': artifact_hash(reduced),
              'selected_fields': {key: ref for key, ref in selected.items() if key in available}}
    origin['sha256'] = artifact_hash(origin)
    try:
        proposal = compile_query_contract(reduced, origin, runtime, {**original, 'projections': accepted})
    except ValueError:
        return blocked('reduced_plan_rejected')
    if not proposal.get('execution_resolution'):
        from .technical_preview import prove_selected_plan
        problems = []
        if proposal.get('query_contract'):
            prove_selected_plan(reduced, origin, proposal['query_contract'], proposal['sql_proposal'], problems=problems)
        return blocked('technical_proof_missing',reason=problems[0] if problems else None)
    if organization_path:
        from .execution import native_fetcher
        from .organization_path import verify_organization_filter
        # Prove the appended route once per frozen preview before fetching any
        # data rows. Reopening a previously executed snapshot uses its receipt.
        proof_path=root/'organization-proofs'/(artifact_hash({'proposal':proposal['execution_resolution'],
                                                               'parameters':parameters})+'.json')
        proof_record={'organization':parameters['org'],'route':organization_path,'verified':True}
        if proof_path.exists():
            if artifact_hash(_load_checked(proof_path))!=artifact_hash(proof_record):
                raise ValueError('Stored organization measurement changed')
        else:
            reason=verify_organization_filter(organization_path,parameters['org'],fetch or native_fetcher(runtime))
            if reason:return blocked('technical_proof_missing',reason=reason)
            _write(proof_path,{**proof_record,'sha256':artifact_hash(proof_record)})

    if lookup_book:
        from report_agent.portal.saved_source_lookups import extend_scoped_preview
        try:
            extended=extend_scoped_preview(lookup_book,proposal,candidate,requirement,runtime,parameters,root,fetch=fetch)
        except Exception as exc:
            _write(root/'saved-lookup-diagnostic.json',{'error_type':type(exc).__name__})
            extended=None
        if extended is not None:
            remaining=set(extended['snapshot']['unretrieved_columns'])
            extended['field_issues'].extend(issue for issue in field_issues if issue['field_id'] in remaining)
            return extended

    # Even a technically valid recovery remains an inspection sample.
    query = {**origin, 'query_contract': proposal['query_contract'],
             'execution_resolution': proposal['execution_resolution'], 'planning_pending': proposal['pending']}
    query['sha256'] = artifact_hash(query)
    attempt_root = root/'partial-previews'/record['sha256']
    _write(attempt_root/'candidate-history'/(origin['sha256']+'.json'), origin)
    _write(attempt_root/('planning-'+origin['sha256']+'.json'), {**proposal, 'sha256': artifact_hash(proposal)})
    preview = preview_candidate(query, reduced, runtime, parameters, attempt_root, fetch=fetch)
    snapshot=expand_snapshot(preview['snapshot'],expected)
    return {'snapshot': snapshot, 'code': ('scoped_organization_recovery' if organization_path else
                                           'scoped_join_subset' if removed else 'scoped_recovery'),
            'field_issues': field_issues}


def expand_snapshot(data, expected):
    """Reinsert absent headings without conflating missing projections with SQL NULL."""
    positions = {column['name']: i for i, column in enumerate(data['columns'])}
    columns = {column['name']: column for column in data['columns']}
    missing = [key for key in expected if key not in positions or key in data.get('unretrieved_columns',[])]
    snapshot = {**data, 'complete': False,
                'columns': [columns.get(key, {'name': key, 'type': 'text'}) for key in expected],
                'rows': [[row[positions[key]] if key in positions else None for key in expected] for row in data['rows']],
                'unretrieved_columns': missing}
    snapshot['sha256'] = artifact_hash(snapshot)
    return snapshot
