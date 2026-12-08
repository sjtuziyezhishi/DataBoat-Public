"""Exact bounded-page transport for a complete original unordered relation.

This is evaluator transport, not a change to report SQL or retrieval budgets.
Exact length-framed UTF-16 bytes, not hashes, carry full row association and
multiplicity. The caller must gate every generated SELECT and independently
bracket source stability before using the result for a benchmark score.
"""
import re
from collections import Counter
import sqlglot
from sqlglot import exp

POLICY = 'exact-typed-relation-keyset-pages-v1'
KEY = '__benchmark_exact_key'
COUNT = '__benchmark_multiplicity'


def _contract(columns):
    if not isinstance(columns, list) or not columns or len(columns) > 5000:
        raise ValueError('Bounded nonempty typed column contract required')
    names = [c.get('name') for c in columns]
    if (any(not isinstance(n, str) or not n for n in names) or len(set(names)) != len(names)
            or any(c.get('type') not in {'text','integer','decimal','boolean','binary','date','datetime'} for c in columns)):
        raise ValueError('Unique exact supported typed columns required')


def build_page_query(tree, columns, *, page_rows, after=None):
    """Return one gated-page query; retain every authored TOP/filter/join."""
    from .registered_broker import _wrapper_options, quote
    _contract(columns)
    if type(page_rows) is not int or not 1 <= page_rows <= 5000:
        raise ValueError('Page budget must be between one and 5000')
    if after is not None and (not isinstance(after, str) or not re.fullmatch(r'(?:[0-9A-F]{4})+', after)):
        raise ValueError('Exact UTF16 hexadecimal continuation required')
    if not isinstance(tree, exp.Select):
        raise ValueError('Original SELECT relation required')
    inner = tree.copy()
    options = _wrapper_options(inner)
    ctes = inner.args.pop('with_', None)
    if inner.args.get('order') and not inner.args.get('limit') and not inner.args.get('offset'):
        inner.set('order', None)
    tags = []
    for c in columns:
        n = quote(c['name']); kind = c['type']
        value = 'CONVERT(nvarchar(max), '+n+')'
        if kind in {'decimal','integer','boolean'}:
            value = 'CONVERT(nvarchar(100), '+n+')'
        elif kind in {'date','datetime'}:
            value = 'CONVERT(nvarchar(50), '+n+', 126)'
        elif kind == 'binary':
            value = 'CONVERT(nvarchar(max), CONVERT(varchar(max), '+n+', 2))'
        tags.append("CASE WHEN "+n+" IS NULL THEN CONVERT(nvarchar(max), N'0') ELSE CONVERT(nvarchar(max), N'1')+"+value+' END')
    # Each frame length is the UTF16 BYTE length. MAX casts precede all
    # concatenation, preventing SQL Server's 4000/8000-byte intermediate cutoff.
    frames = ["CONVERT(nvarchar(max), DATALENGTH("+tag+"))+N':'+("+tag+")" for tag in tags]
    framed = ' + '.join('('+frame+')' for frame in frames)
    encoded = 'CONVERT(varchar(max), CONVERT(varbinary(max), '+framed+'), 2) COLLATE Latin1_General_BIN2'
    relation = inner.sql(dialect='tsql', comments=False).rstrip(';')
    raw = ('SELECT TOP ('+str(page_rows)+') '+quote(KEY)+', '
           'CONVERT(varchar(100), COUNT_BIG(*)) AS '+quote(COUNT)+' FROM '
           '(SELECT '+encoded+' AS '+quote(KEY)+' FROM ('+relation+') AS original_complete_relation) AS exact_encoded_relation ')
    if after is not None:
        raw += 'WHERE '+quote(KEY)+" > '"+after+"' COLLATE Latin1_General_BIN2 "
    raw += 'GROUP BY '+quote(KEY)+' ORDER BY '+quote(KEY)+' ASC'
    outer = sqlglot.parse_one(raw, read='tsql')
    if ctes:
        outer.set('with_', ctes)
    if options:
        outer.set('options', options)
    return outer.sql(dialect='tsql', comments=False)


def decode_row(key, columns):
    """Decode exact UTF16 frames to the existing typed result contract."""
    from .registered_broker import _convert_tagged_row
    _contract(columns)
    if not isinstance(key, str) or not re.fullmatch(r'(?:[0-9A-F]{4})+', key):
        raise ValueError('Invalid exact row encoding')
    raw = bytes.fromhex(key); position = 0; tags = {}
    for column in columns:
        digits = bytearray()
        while position + 2 <= len(raw) and raw[position:position+2] != b':\0':
            digits.extend(raw[position:position+2]); position += 2
        if position + 2 > len(raw):
            raise ValueError('Missing frame length separator')
        try:
            length = digits.decode('utf-16le')
        except UnicodeError as error:
            raise ValueError('Invalid frame length') from error
        if not re.fullmatch(r'(?:0|[1-9][0-9]{0,9})', length):
            raise ValueError('Invalid frame byte length')
        position += 2; size = int(length)
        if size < 2 or size % 2 or position + size > len(raw):
            raise ValueError('Invalid exact frame boundary')
        try:
            tag = raw[position:position+size].decode('utf-16le')
        except UnicodeError as error:
            raise ValueError('Invalid exact frame Unicode') from error
        position += size; tags[column['name']] = tag
    if position != len(raw):
        raise ValueError('Trailing exact row data')
    return _convert_tagged_row(tags, columns)


def collect_complete_relation(tree, columns, fetch, *, page_rows, max_pages, expected_total):
    """Collect distinct exact rows with multiplicities through a gated fetch.

    An explicit evaluator max_pages bounds total work. Exhaustion and a separate
    original-relation COUNT must both verify; partial pages never authorize data
    correctness. The caller owns endpoint, artifact and reference brackets.
    """
    _contract(columns)
    if type(max_pages) is not int or not 1 <= max_pages <= 10000:
        raise ValueError('Explicit finite total page budget required')
    if type(expected_total) is not int or expected_total < 0:
        raise ValueError('Independent exact original relation count required')
    rows = []; counts = []; continuation = None; page_queries = []
    for number in range(max_pages):
        query = build_page_query(tree, columns, page_rows=page_rows, after=continuation)
        page = fetch(query, page_rows)
        if not isinstance(page, list) or len(page) > page_rows:
            raise ValueError('Invalid or overbudget exact page')
        page_queries.append(query)
        for item in page:
            if not isinstance(item, dict) or set(item) != {KEY, COUNT}:
                raise ValueError('Exact page schema mismatch')
            key = item[KEY]; count = item[COUNT]
            if not isinstance(count, str) or not re.fullmatch(r'[1-9][0-9]*', count):
                raise ValueError('Exact positive multiplicity required')
            row = decode_row(key, columns)
            if continuation is not None and key <= continuation:
                raise ValueError('Exact page continuation is not strictly increasing')
            continuation = key; rows.append(row); counts.append(int(count))
        if len(page) < page_rows:
            if sum(counts) != expected_total:
                raise ValueError('Complete page multiplicity differs from independent relation count')
            return {'columns': columns, 'rows': rows, 'row_multiplicities': counts,
                    'complete_relation': {'policy': POLICY, 'complete': True,
                        'exact_row_count': expected_total, 'distinct_encoded_rows': len(rows),
                        'pages': len(page_queries), 'page_rows': page_rows, 'max_pages': max_pages,
                        'exhaustion_observed': True, 'independent_count_verified': True,
                        'row_association_preserved': True, 'hash_equality_used': False},
                    'page_queries': page_queries}
    raise ValueError('Complete relation total page budget exhausted; no partial score')


def exact_relation_counters(table):
    """Return canonical full-row and per-column counters without expanding rows."""
    from .result_equivalence import _cell
    columns = table['columns']; _contract(columns)
    rows = table['rows']; multiplicities = table.get('row_multiplicities', [1]*len(rows))
    if len(rows) != len(multiplicities) or any(type(n) is not int or n <= 0 for n in multiplicities):
        raise ValueError('Invalid exact relation multiplicities')
    if 'row_multiplicities' in table:
        proof = table.get('complete_relation', {})
        if (proof.get('policy') != POLICY or proof.get('complete') is not True
                or proof.get('exhaustion_observed') is not True or proof.get('independent_count_verified') is not True
                or proof.get('row_association_preserved') is not True
                or proof.get('hash_equality_used') is not False
                or type(proof.get('exact_row_count')) is not int
                or proof.get('exact_row_count') != sum(multiplicities)
                or type(proof.get('page_rows')) is not int or not 1 <= proof['page_rows'] <= 5000
                or type(proof.get('max_pages')) is not int or not 1 <= proof['max_pages'] <= 10000
                or type(proof.get('pages')) is not int or not 1 <= proof['pages'] <= proof['max_pages']
                or len(rows) >= proof['pages'] * proof['page_rows']
                or type(proof.get('distinct_encoded_rows')) is not int
                or proof.get('distinct_encoded_rows') != len(rows)):
            raise ValueError('Unverified complete relation')
    ordering = sorted(range(len(columns)), key=lambda i: columns[i]['name'])
    schema = tuple((columns[i]['name'], columns[i]['type']) for i in ordering)
    whole = Counter(); fields = {c['name']: Counter() for c in columns}
    for row, count in zip(rows, multiplicities):
        if not isinstance(row, list) or len(row) != len(columns):
            raise ValueError('Invalid exact relation width')
        normalized = [_cell(v, c['type']) for v,c in zip(row,columns)]
        whole[tuple(normalized[i] for i in ordering)] += count
        for c, value in zip(columns, normalized):
            fields[c['name']][value] += count
    return schema, whole, fields
