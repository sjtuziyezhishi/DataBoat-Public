"""Path-bound pending delivery for SQL embedded outside top-level datasets.

No name-based lookup, connection, model call, CPT script or source SQL execution.
"""
import hashlib
import xml.etree.ElementTree as ET
from xml.dom import minidom

import sqlglot
from sqlglot import exp

from report_agent.ingestion.finereport_xml import parse_finereport_xml


def query_scopes(raw):
    """Inventory Query elements by element-child ordinal, including local owners."""
    root = parse_finereport_xml(raw)
    if root.tag != 'WorkBook': raise ValueError('CPT root must be WorkBook')
    owners = {id(node): 'dataset-%03d' % i for i, node in enumerate(root.findall('.//TableData'), 1)}
    rows = []
    def walk(node, path, ancestry):
        if node.tag == 'Query':
            owner = next(((p, n) for p, n in reversed(ancestry) if n.tag == 'TableData'), None)
            parent = ancestry[-1][1] if ancestry else None
            top = (parent is not None and parent.tag == 'TableData' and len(ancestry) == 3 and
                   ancestry[0][1] is root and ancestry[1][1].tag == 'TableDataMap')
            text = ''.join(node.itertext())
            rows.append({'scope_id': 'query:' + '/'.join(map(str, path)), 'query_path': list(path),
                'top_level': top, 'owner_path': list(owner[0]) if owner else None,
                'owner_name': owner[1].get('name') if owner else None,
                'source_dataset_id': owners.get(id(owner[1])) if owner else None,
                'source_sql': text, 'source_sql_sha256': hashlib.sha256(text.encode()).hexdigest(),
                'source_query_xml': ET.tostring(node, encoding='unicode'),
                'query_is_text_only': not len(node)})
        for i, child in enumerate(node):
            walk(child, path + (i,), ancestry + [(path, node)])
    walk(root, (), [])
    return rows


def execution_query_scopes(raw):
    """Outermost Query bodies are execution units; inner paths remain audited."""
    inventory = query_scopes(raw)
    return [r for r in inventory if not any(
        len(parent['query_path']) < len(r['query_path']) and
        r['query_path'][:len(parent['query_path'])] == parent['query_path']
        for parent in inventory)]


def _at(root, path):
    node = root
    for index in path:
        if type(index) is not int or index < 0: raise ValueError('Invalid query path')
        node = list(node)[index]
    return node


def validate_scoped_query_replacement(before, after, paths):
    """Allow only explicit Query body changes; all other structure is fixed."""
    old = parse_finereport_xml(before); new = parse_finereport_xml(after)
    paths = [tuple(p) for p in paths]
    if len(set(paths)) != len(paths): raise ValueError('Duplicate query scope')
    for path in paths:
        for root in [old, new]:
            node = _at(root, path)
            if node.tag != 'Query': raise ValueError('Scope is not a Query')
            # The Query body is the explicitly replaced execution scope. Any
            # original query-body XML is archived, rather than left executable.
            for child in list(node): node.remove(child)
            node.text = '__SCOPED_PENDING_QUERY__'
    if ET.tostring(old) != ET.tostring(new):
        raise ValueError('Template changed outside explicit pending query scopes')


def _pending_query(sql, max_rows):
    names = []
    try:
        trees = sqlglot.parse(sql, read='tsql')
        if len(trees) == 1 and isinstance(trees[0], exp.Select):
            names = [e.alias_or_name for e in trees[0].expressions
                     if not e.is_star and e.alias_or_name and e.alias_or_name != '*']
    except sqlglot.errors.SqlglotError:
        pass
    names = list(dict.fromkeys(names))
    quoted = lambda name: '[' + name.replace(']', ']]') + ']'
    query = 'SELECT TOP (' + str(max_rows) + ') ' + ', '.join(
        'CAST(NULL AS nvarchar(max)) AS ' + quoted(name)
        for name in names or ['__pending_review__']) + ' WHERE 1 = 0'
    # Reuse the same formal pending-connection grammar. Its minimal synthetic
    # workbook is source-free; this does not validate or execute original SQL.
    from .original_migration import validate_pending_interface
    validate_pending_interface(query)
    return query, names


def deliver_nested_pending(source, candidate, max_rows):
    """Replace every non-top-level Query, preserving exact original SQL privately."""
    if type(max_rows) is not int or max_rows < 1: raise ValueError('Finite positive row budget required')
    from .template_contract import validate_template_preserved
    inventory = query_scopes(source)
    validate_template_preserved(source, candidate, query_body_paths=[
        r['query_path'] for r in inventory if r['top_level'] and not r['query_is_text_only']])
    # A Query nested inside another Query belongs to that outer executable
    # body. Replace once at its root; never guess how the engine concatenates it.
    roots = execution_query_scopes(source)
    scopes = [r for r in roots if not r['top_level']]
    if not scopes: return candidate, []
    document = minidom.parseString(candidate)
    modern = int(document.documentElement.getAttribute('xmlVersion') or '0') >= 20091127
    records = []
    # Source fingerprints are checked against the intermediate CPT before any
    # mutation. This also rejects shifted paths, duplicate-name guesses or a
    # previous transform that changed a nested source query without evidence.
    intermediate = parse_finereport_xml(candidate)
    for scope in scopes:
        node = _at(intermediate, scope['query_path'])
        if node.tag != 'Query' or ET.tostring(node, encoding='unicode') != scope['source_query_xml']:
            raise ValueError('Nested source query fingerprint/path mismatch')
    for scope in scopes:
        node = document.documentElement
        for index in scope['query_path']:
            node = [child for child in node.childNodes if child.nodeType == child.ELEMENT_NODE][index]
        if node.tagName != 'Query': raise ValueError('Nested query scope changed')
        query, names = _pending_query(scope['source_sql'], max_rows)
        while node.firstChild: node.removeChild(node.firstChild)
        encoded = query.replace(']', ']A') if modern else query.replace(']]', ']]A')
        node.appendChild(document.createCDATASection(encoded))
        records.append({**scope, 'state': 'pending_implementation', 'name': scope['owner_name'],
            'dataset_id': scope['scope_id'], 'owner': 'framework_manager',
            'reason': 'nested_query_migration_unimplemented', 'output_fields': names,
            'field_contract_complete': False, 'placeholder_query': True,
            'replacement_query': query, 'source_sql_executable_in_candidate': False,
            'covered_query_paths': [r['query_path'] for r in inventory
                if r['query_path'][:len(scope['query_path'])] == scope['query_path']],
            'requires_company_answer': False, 'business_approved': False})
    result = document.toxml(encoding='utf-8')
    validate_scoped_query_replacement(candidate, result, [r['query_path'] for r in records])
    return result, records
