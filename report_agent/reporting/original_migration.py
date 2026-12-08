"""Replace all original dataset queries without rebuilding any report page."""
import xml.etree.ElementTree as ET
import hashlib
import json
from pathlib import Path
from report_agent.ingestion.finereport_xml import parse_finereport_xml
from .template_contract import validate_template_preserved,require_complete_dataset_coverage


def build_staged_original_migration(source, sql_by_name, connection_by_name, pending_names):
    """Deliver available queries in the original UI; isolate unavailable sources.

    Pending definitions remain structurally intact and use an intentionally
    unconfigured connection. They must never silently query the old database.
    This is a stage deliverable, not a claim of complete migration or approval.
    """
    pending = set(pending_names)
    if pending & set(sql_by_name):
        raise ValueError('A source cannot be both available and pending')
    if set(connection_by_name) != set(sql_by_name):
        raise ValueError('Available sources require explicit connections')
    require_complete_dataset_coverage(source, set(sql_by_name) | pending)
    root = parse_finereport_xml(source)
    queries = dict(sql_by_name)
    connections = dict(connection_by_name)
    for node in root.findall('./TableDataMap/TableData'):
        name = node.get('name')
        if name in pending:
            queries[name] = node.findtext('Query')
            connections[name] = '__PENDING_REVIEW_DO_NOT_CONNECT__'
    return build_original_migration(source, queries, connections)


def validate_pending_interface(sql):
    """Only the formal bounded NULL interface may use a pending connection."""
    import sqlglot
    from sqlglot import exp
    trees = sqlglot.parse(sql, read='tsql')
    tree = trees[0] if len(trees) == 1 else None
    def null_projection(expression):
        return (isinstance(expression, exp.Alias) and isinstance(expression.this, exp.Cast) and
                isinstance(expression.this.this, exp.Null) and
                expression.this.args['to'].sql(dialect='tsql').upper() == 'NVARCHAR(MAX)')
    limit = tree.args.get('limit') if isinstance(tree, exp.Select) else None
    bounded = (isinstance(limit, exp.Limit) and isinstance(limit.expression, exp.Literal) and
               limit.expression.is_int and int(limit.expression.this) > 0 and
               not any(v for k, v in limit.args.items() if k != 'expression'))
    if (not isinstance(tree, exp.Select) or any(tree.find_all(exp.Table)) or not bounded or
            any(v for k, v in tree.args.items() if k not in {'expressions', 'limit', 'where'}) or not tree.expressions or
            not all(null_projection(e) for e in tree.expressions) or
            tree.args.get('where') is None or
            tree.args['where'].sql(dialect='tsql') != 'WHERE 1 = 0'):
        raise ValueError('Pending connection requires a table-free zero-row query')


def build_original_migration(source: bytes, sql_by_name: dict[str,str], connection_by_name: dict[str,str],
                             *, pending_connection_names=()) -> bytes:
    validate_template_preserved(source,source)
    require_complete_dataset_coverage(source,set(sql_by_name))
    if set(connection_by_name)!=set(sql_by_name):
        raise ValueError('Every dataset needs an explicit target named connection')
    pending_connections = set(pending_connection_names)
    if not pending_connections <= set(sql_by_name):
        raise ValueError('Pending connections require an explicit pending query')
    if not sql_by_name:
        return source
    root=ET.fromstring(source)
    query_body_paths = [(i, j, k) for i, data_map in enumerate(root) if data_map.tag == 'TableDataMap'
                        for j, dataset in enumerate(data_map) if dataset.tag == 'TableData'
                        for k, query in enumerate(dataset) if query.tag == 'Query' and len(query)]
    for node in root.findall('./TableDataMap/TableData'):
        name=node.get('name')
        query=node.find('Query')
        if query is None:continue
        sql=sql_by_name[name]
        if not isinstance(sql,str) or not sql.strip():raise ValueError('Empty target SQL: '+name)
        if name in pending_connections:
            # Formal partial delivery permits only its own table-free zero-row
            # interface on an unverified original connection.
            validate_pending_interface(sql)
            continue
        connection=node.find('Connection')
        target=connection_by_name[name]
        if connection is None or not target.strip():raise ValueError('Missing connection: '+name)
        if connection.get('class')!='com.fr.data.impl.NameDatabaseConnection':raise ValueError('Unsupported connection shape')
        database_name=connection.find('DatabaseName')
        if database_name is None:raise ValueError('Missing named connection DatabaseName')
        query.text=sql
        database_name.text=target
    # Preserve FineReport CDATA events: an XML-equivalent text serialization
    # can corrupt SQL comparisons in its custom reader.
    from xml.dom import minidom
    document=minidom.parseString(source)
    data_maps=[n for n in document.documentElement.childNodes if n.nodeType==n.ELEMENT_NODE and n.tagName=='TableDataMap']
    for node in [child for data_map in data_maps for child in data_map.childNodes]:
        if node.nodeType!=node.ELEMENT_NODE or node.tagName!='TableData':continue
        name=node.getAttribute('name')
        queries=[n for n in node.childNodes if n.nodeType==n.ELEMENT_NODE and n.tagName=='Query']
        if not queries:continue
        query=queries[0]
        changes = [(query, sql_by_name[name])]
        if name not in pending_connections:
            database=node.getElementsByTagName('Connection')[0].getElementsByTagName('DatabaseName')[0]
            changes.append((database, connection_by_name[name]))
        for target,value in changes:
            if ']]>' in value:raise ValueError('Unsupported CDATA terminator')
            while target.firstChild:target.removeChild(target.firstChild)
            modern=int(document.documentElement.getAttribute('xmlVersion') or '0')>=20091127
            encoded=value.replace(']',']A') if modern else value.replace(']]',']]A')
            target.appendChild(document.createCDATASection(encoded))
    result=document.toxml(encoding='utf-8')
    validate_template_preserved(source,result,query_body_paths=query_body_paths)
    return result


def write_original_candidate(manifest_path: Path, output_path: Path) -> dict:
    """Offline assembly only; a preserved template is not business acceptance."""
    manifest_path = Path(manifest_path).resolve()
    output_path = Path(output_path).resolve()
    manifest = json.loads(manifest_path.read_text(encoding='utf-8-sig'))
    source_path = (manifest_path.parent / manifest['source_cpt']).resolve()
    if output_path == source_path or output_path.exists():
        raise ValueError('Refusing to overwrite source or existing candidate')
    source = source_path.read_bytes()
    source_hash = hashlib.sha256(source).hexdigest()
    if source_hash != manifest['source_sha256']:
        raise ValueError('Original source fingerprint changed')
    rows = manifest['datasets']
    names = [row['name'] for row in rows]
    if len(names) != len(set(names)):
        raise ValueError('Duplicate dataset names in migration manifest')
    require_complete_dataset_coverage(source, set(names))
    sql_by_name = {row['name']: (manifest_path.parent / row['sql_file']).read_text(encoding='utf-8-sig') for row in rows}
    connections = {row['name']: row['connection'] for row in rows}
    candidate = build_original_migration(source, sql_by_name, connections)
    # Exclusive creation preserves all earlier deliverables, including concurrent ones.
    with output_path.open('xb') as stream:
        stream.write(candidate)
    return {'source_sha256': source_hash,
            'candidate_sha256': hashlib.sha256(candidate).hexdigest(),
            'dataset_count': len(rows), 'template_preserved': True,
            'business_validation': 'not_performed', 'human_approval': 'pending'}
