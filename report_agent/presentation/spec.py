"""Strict, non-executable presentation configuration."""
import re

NUMERIC = {'decimal', 'numeric', 'integer', 'int', 'bigint', 'smallint', 'money'}
TYPES = NUMERIC | {'string', 'text', 'varchar', 'nvarchar', 'date', 'datetime', 'datetime2', 'timestamp', 'boolean', 'bool'}


def column_type(value):
    if not isinstance(value, str):
        raise ValueError('Column type must be a string')
    base = value.lower().strip()
    if not re.fullmatch(r'[a-z]+(?:\(\d+(?:,\s*\d+)?\))?', base):
        raise ValueError('Unsupported column type')
    base = base.split('(')[0]
    if base not in TYPES:
        raise ValueError('Unsupported column type')
    return base


def validate_spec(spec, snapshot=None):
    if not isinstance(spec, dict) or set(spec) - {'title', 'columns', 'charts', 'scope', 'report_id', 'revision_id','query_fields'}:
        raise ValueError('Unsupported presentation configuration')
    if not isinstance(spec.get('title'), str) or not isinstance(spec.get('scope', {}), dict):
        raise ValueError('Title and scope required')
    columns = spec.get('columns')
    if not isinstance(columns, list) or not columns:
        raise ValueError('Columns required')
    names = []
    for col in columns:
        if not isinstance(col, dict) or set(col) - {'name', 'label', 'decimals', 'unit'}:
            raise ValueError('Unsupported column configuration')
        if not isinstance(col.get('name'), str) or not col['name'] or not isinstance(col.get('label'), str):
            raise ValueError('Column name and label required')
        if 'unit' in col and not isinstance(col['unit'], str):
            raise ValueError('Unit must be text')
        if 'decimals' in col and (type(col['decimals']) is not int or not 0 <= col['decimals'] <= 28):
            raise ValueError('Invalid decimal precision')
        names.append(col['name'])
    if len(names) != len(set(names)):
        raise ValueError('Duplicate columns')
    if 'query_fields' in spec and (not isinstance(spec['query_fields'],list) or
            len(spec['query_fields'])!=len(set(spec['query_fields'])) or any(n not in names for n in spec['query_fields'])):
        raise ValueError('Unknown query fields')
    types = {}
    if snapshot is not None:
        for col in snapshot.get('columns', []):
            if not isinstance(col, dict) or not isinstance(col.get('name'), str) or col['name'] in types:
                raise ValueError('Invalid snapshot columns')
            types[col['name']] = column_type(col.get('type'))
        if any(name not in types for name in names):
            raise ValueError('Unknown presentation column')
        if any('decimals' in col and types[col['name']] not in NUMERIC for col in columns):
            raise ValueError('Precision requires numeric column')
    charts = spec.get('charts', [])
    if not isinstance(charts, list):
        raise ValueError('Charts must be a list')
    for chart in charts:
        if not isinstance(chart, dict) or set(chart) != {'kind', 'dimension', 'metric'}:
            raise ValueError('Unsupported chart configuration')
        if chart['kind'] not in {'bar', 'line'} or chart['dimension'] not in names or chart['metric'] not in names:
            raise ValueError('Unsupported chart')
        if types and types[chart['metric']] not in NUMERIC:
            raise ValueError('Chart metric must be numeric')
    return types
