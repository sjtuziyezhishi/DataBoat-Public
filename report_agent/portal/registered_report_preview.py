"""Administrator-registered inspection queries for a specific Excel contract."""
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import sqlglot
from sqlglot import exp

from report_agent.execution.registered_namespaces import RegisteredNamespaceCatalog, validate_registered_read_only_sql
from report_agent.requirements.contracts import artifact_hash
from report_agent.requirements.execution import _bind, execute_query, native_fetcher
from report_agent.requirements.partial_preview import expand_snapshot
from report_agent.requirements.workflow import _load_checked, _read, _write
from .saved_source_lookups import compile_saved_lookup, saved_lookup_notice, saved_lookup_runtime


def match_report_preview(path, excel, requirement):
    if not path or not excel or requirement.get('guidance') or requirement.get('unknowns'):
        return None
    recipe = _load_checked(Path(path))
    if (excel['sha256'] != recipe['workbook_sha256'] or excel['sheet'] != recipe['sheet']
            or set(requirement['scope']) != {'organization'}
            or requirement['scope']['organization'] != {'state': 'confirmed', 'value': recipe['organization']}):
        return None
    return recipe


def report_preview_tables(job):
    recipe = job.get('registered_report_preview') or {}
    return recipe.get('discovery_tables', [])


def current_report_preview(path, directory, requirement, job):
    frozen = job.get('registered_report_preview')
    if not path or not (directory/'excel-import.json').is_file():
        return frozen
    return match_report_preview(path, _read(directory/'excel-import.json'), requirement) or frozen


def _selected_projection(recipe, label, ref):
    spec = recipe['columns'].get(label)
    if not spec or not ref:
        return None
    matches = [item for item in (spec, *spec.get('variants', []))
               if item['ref_id'].casefold() == ref.casefold()]
    if len(matches) > 1:
        raise ValueError('Registered preview has conflicting projections for one source')
    return matches[0] if matches else None


def registered_preview_covers(recipe, requirement, accepted, lookup_book=None, managed_fields=()):
    tree = _scoped_select(recipe) if lookup_book else None
    return all(field['id'] in managed_fields or _selected_projection(recipe, field['label'], accepted[field['id']])
               or compile_saved_lookup(tree,accepted[field['id']],field['id'],lookup_book)
               for field in requirement['fields'] if field['id'] in accepted)


def _scoped_select(recipe):
    trees = sqlglot.parse(recipe['sql'], read='tsql')
    if len(trees) != 1 or not isinstance(trees[0], exp.Select):
        raise ValueError('Registered preview requires one SELECT')
    tree = trees[0]
    where = tree.args.get('where')
    terms = list(where.this.flatten()) if where and isinstance(where.this, exp.And) else [where.this] if where else []
    column = sqlglot.parse_one(recipe['org_column'], read='tsql')
    if (not isinstance(column, exp.Column) or not column.table
            or not any(isinstance(term, exp.EQ) and term.this == column
                       and isinstance(term.expression, exp.Parameter)
                       and term.expression.name == 'org' for term in terms)):
        raise ValueError('Registered preview requires an exact top-level organization filter')
    return tree


def preview_registered_report(recipe, requirement, accepted, runtime, root, *, fetch=None, as_of=None,
                              lookup_book=None, decisions=None, managed_fields=()):
    organization = recipe['organization']
    if requirement['scope'] != {'organization': {'state': 'confirmed', 'value': organization}}:
        raise ValueError('Registered preview organization changed')
    as_of = date.fromisoformat(as_of) if as_of else datetime.now(ZoneInfo('Asia/Shanghai')).date()
    parameters = {'org': organization, 'as_of': as_of.isoformat()}
    tree = _scoped_select(recipe)
    columns = [{'name': 'row_identity', 'type': 'integer'}]
    original = {projection.alias_or_name: projection for projection in tree.expressions}
    if len(original) != len(tree.expressions) or 'row_identity' not in original:
        raise ValueError('Registered preview requires a stable row identity')
    projections = [original['row_identity']]
    selected = {}
    looked_up = set()
    decisions=decisions or {}
    issues = []
    for field in requirement['fields']:
        key, label = field['id'], field['label']
        ref = accepted.get(key)
        decision=decisions.get(key)
        action=decision['action'] if decision else {}
        if key in managed_fields and (not action or action['kind']=='leave_blank'):
            message=label+('：已选择暂留空。' if action else '：等待选择处理口径。')
            issues.append({'field_id':key,'severity':'warning','message':message})
            continue
        if action.get('kind')=='projection':
            spec={'projection':action['projection'],'type':action['type']}
        else:
            ref=action['ref_id'] if action.get('kind')=='alternative' else ref
            spec = _selected_projection(recipe, label, ref)
        lookup = None if spec else compile_saved_lookup(tree,ref,key,lookup_book)
        if lookup:
            projection, spec = lookup
            looked_up.add(key)
        elif spec:
            projection = exp.alias_(original[spec.get('projection', label)].this.copy(), key, quoted=True)
        else:
            reason = ('所选 '+ref.removeprefix('schema:u9:column:')+' 还没有可核验的取数路径。'
                      if ref else '尚未保存取数来源。')
            issues.append({'field_id': key, 'severity': 'warning',
                           'message': label+'：'+reason})
            continue
        selected[key] = spec
        columns.append({'name': key, 'type': spec['type']})
        projections.append(projection)
    if not selected:
        return {'snapshot': None, 'code': 'no_verified_projections', 'field_issues': issues}
    tree.set('expressions', projections)
    tree = tree.limit(21)
    params = {key: val for key, val in parameters.items()
              if any(node.name == key for node in tree.find_all(exp.Parameter))}
    sql = _bind(tree, params).sql(dialect='tsql', comments=False)
    if looked_up:
        runtime = saved_lookup_runtime(lookup_book,runtime)
    catalog = RegisteredNamespaceCatalog(runtime['resources'])
    validate_registered_read_only_sql(sql, 21, catalog, default_database=runtime['database'])
    contract_hash = artifact_hash({'recipe': recipe, 'runtime': runtime, 'accepted': accepted,
                                   **({'conflict_decisions':decisions,'managed_fields':sorted(managed_fields)} if managed_fields else {}),
                                   **({'lookup_book':lookup_book['sha256']} if looked_up else {})})
    plan = {'probe_sql': sql, 'columns': columns, 'max_rows': 20, 'source_id': runtime['source_id'],
            'query_sha256': artifact_hash({'sql': sql}), 'parameters_sha256': artifact_hash(params),
            'contract_sha256': contract_hash}
    key = artifact_hash({'plan': plan, 'requirement_sha256': artifact_hash(requirement)})
    target = root/'registered-previews'/(key+'.json')
    if target.exists():
        return _load_checked(target)['result']

    real_fetch = fetch or native_fetcher(runtime)
    age_columns = [field for field, spec in selected.items() if spec.get('operation') == 'elapsed_days']

    def unique_rows(statement, limit):
        rows = real_fetch(statement, limit)
        if any(type(row.get('row_identity')) is not int for row in rows):
            raise ValueError('Missing registered preview row identity')
        if len({row['row_identity'] for row in rows}) != len(rows):
            raise ValueError('Registered preview joined duplicate detail rows')
        values = [dict(row) for row in rows]
        for row in values:
            for field in age_columns:
                start = row[field]
                if isinstance(start, str):
                    start = date.fromisoformat(start)
                if isinstance(start, datetime):
                    start = start.date()
                row[field] = (as_of - start).days if start is not None and start <= as_of else None
        return values

    snapshot = execute_query(plan, unique_rows)
    snapshot['columns'].pop(0)
    snapshot['rows'] = [row[1:] for row in snapshot['rows']]
    for index, column in enumerate(snapshot['columns']):
        key = column['name']
        coverage = sum(row[index] is not None and row[index] != '' for row in snapshot['rows'])
        if key in decisions:
            decision=decisions[key]
            label=next(f['label'] for f in requirement['fields'] if f['id']==key)
            issues.append({'field_id':key,'severity':'warning',
                           'message':label+'：已采用「'+decision['label']+'」。本次 '+str(len(snapshot['rows']))
                           +' 行样本中，'+str(coverage)+' 行有值。'})
        if snapshot['rows'] and not coverage:
            snapshot.setdefault('unretrieved_columns', []).append(key)
        if key in looked_up:
            label=next(f['label'] for f in requirement['fields'] if f['id']==key)
            note=saved_lookup_notice(label,(row[index] for row in snapshot['rows']),len(snapshot['rows']))
            if note:
                issues.append({'field_id': key, 'severity': 'warning', 'message': note})
        if selected[key].get('note'):
            issues.append({'field_id': key, 'severity': 'warning',
                           'message': selected[key]['note'].format(as_of=as_of, coverage=coverage,
                                                                  total=len(snapshot['rows']))})
    snapshot = expand_snapshot(snapshot, [field['id'] for field in requirement['fields']])
    result = {'snapshot': snapshot, 'code': 'registered_source_preview', 'field_issues': issues}
    record = {'result': result, 'query_sha256': plan['query_sha256'], 'as_of': as_of.isoformat(),
              'contract_sha256': contract_hash}
    _write(target, {**record, 'sha256': artifact_hash(record)})
    return result


def execute_registered_report_preview(job, requirement, selection, root, *, lookup_book=None,
                                      decisions=None, managed_fields=()):
    recipe = job['registered_report_preview']
    if recipe['sha256'] != artifact_hash(recipe):
        raise ValueError('Registered preview recipe changed')
    if any(record.get('notes', '').strip() for role in selection['roles'].values() for record in role.values()):
        return None
    runtime = _load_checked(Path(recipe['runtime']))
    if runtime['sha256'] != recipe['runtime_sha256']:
        raise ValueError('Registered preview runtime changed')
    return preview_registered_report(recipe, requirement, selection['consensus'], runtime, root,
                                     lookup_book=lookup_book,decisions=decisions,managed_fields=managed_fields)
