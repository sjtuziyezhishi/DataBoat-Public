"""Deterministic static reports. No database or model execution occurs here."""
import csv
import hashlib
import html
import io
import json
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP, localcontext
from pathlib import Path

from .spec import NUMERIC, validate_spec


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False, default=lambda x: str(x) if isinstance(x, Decimal) else (_ for _ in ()).throw(ValueError('Unsupported value')))


def _escape(value):
    return html.escape(str(value), quote=True)


def _number(value):
    if isinstance(value, bool) or isinstance(value, float) or not isinstance(value, (str, int, Decimal)):
        raise ValueError('Numeric values require exact decimal encoding')
    try:
        number = Decimal(value)
    except InvalidOperation as exc:
        raise ValueError('Invalid decimal') from exc
    if not number.is_finite():
        raise ValueError('Non-finite decimal')
    return number


def _display(value, col, kind=None):
    if value is None:
        return 'NULL'
    if 'decimals' in col:
        number = _number(value)
        with localcontext() as ctx:
            ctx.prec = max(50, len(number.as_tuple().digits) + abs(number.adjusted()) + col['decimals'] + 5)
            return format(number.quantize(Decimal(1).scaleb(-col['decimals']), rounding=ROUND_HALF_UP), 'f')
    if kind in NUMERIC:
        number=_number(value)
        if number==0:return '0'
        plain=format(number,'f')
        return plain.rstrip('0').rstrip('.') if '.' in plain else plain
    return str(value)


def _csv_cell(value):
    text = '' if value is None else str(value)
    # Spreadsheet applications ignore leading whitespace before formula prefixes.
    return "'" + text if text.lstrip().startswith(('=', '+', '-', '@')) or text.startswith(('\t', '\r', '\n')) else text


def _charts(spec, rows, positions):
    result = []
    for chart in spec.get('charts', []):
        # Each source row is a separate point: no grouping or cross-currency sums.
        points = [(row[positions[chart['dimension']]], row[positions[chart['metric']]]) for row in rows]
        values = [_number(value) for _, value in points if value is not None]
        scale = max([abs(value) for value in values] + [Decimal(1)])
        marks = []
        previous = None
        for i, (label, value) in enumerate(points):
            if value is None:
                previous = None
                continue
            number = _number(value)
            with localcontext() as ctx:
                ctx.prec = 50
                y = Decimal(100) - number / scale * 80
            x = 20 + i * 45
            if chart['kind'] == 'line' and previous is not None:
                marks.append(f'<line x1="{previous[0]}" y1="{previous[1]}" x2="{x}" y2="{y}"/>')
            marks.append(f'<circle cx="{x}" cy="{y}" r="4" data-value="{_escape(value)}"><title>{_escape(label)}: {_escape(value)}</title></circle>' if chart['kind'] == 'line' else f'<rect x="{x}" y="{min(y, Decimal(100))}" width="25" height="{abs(y - Decimal(100))}" data-value="{_escape(value)}"><title>{_escape(label)}: {_escape(value)}</title></rect>')
            previous = (x, y)
        result.append(f'<figure><figcaption>{_escape(chart["metric"])}（逐行展示，不作跨币种汇总）</figcaption><svg role="img" aria-label="{_escape(chart["metric"])}" viewBox="0 0 {max(300, len(points)*45+30)} 200">{"".join(marks)}</svg></figure>')
    return ''.join(result)


def normalize_pending(pending,*,has_snapshot):
    result=[]
    for item in pending or []:
        if isinstance(item,str):
            try:parsed=json.loads(item)
            except (ValueError,TypeError):parsed=item
        else:parsed=item
        if isinstance(parsed,dict):
            if parsed.get('code')=='semantic_confirmation_pending':
                text='字段含义、组织范围或表间关联仍待核对，当前方案尚未确认。'
            else:text=str(parsed.get('message') or parsed.get('reason') or _json(parsed))
        else:text=str(parsed)
        # Actual execution evidence overrides legacy delivery-state prose. This
        # is presentation consistency only; it never authorizes a query.
        if has_snapshot and any(claim in text for claim in ('尚未取得数据','未执行查询','未执行取数','未取得可安全展示的数据','当前未取得数据')):
            continue
        if not has_snapshot and '真实样本' in text:
            text='当前尚未取得数据；仅展示已选字段表头，不能作为完整业务报表。'
        if text not in result:result.append(text)
    return result


def render_report(spec: dict, snapshot: dict | None, output: Path, *, pending: list | None = None) -> dict:
    allowed_snapshot_keys = {'columns', 'rows', 'complete', 'query_sha256', 'parameters_sha256', 'executed_at', 'source_id', 'unretrieved_columns'}
    if snapshot is not None and (not isinstance(snapshot, dict) or set(snapshot) - allowed_snapshot_keys):
        raise ValueError('Unsupported snapshot metadata; supply only presentation-safe fields')
    types = validate_spec(spec, snapshot)
    rows = [] if snapshot is None else snapshot.get('rows')
    if not isinstance(rows, list):
        raise ValueError('Snapshot rows required')
    unavailable = (snapshot or {}).get('unretrieved_columns', [])
    if (not isinstance(unavailable, list) or any(name not in types for name in unavailable)
            or (unavailable and (snapshot['complete'] or len(set(unavailable)) == len(types)))):
        raise ValueError('Invalid unqueried snapshot columns')
    if snapshot is not None:
        if type(snapshot.get('complete')) is not bool:
            raise ValueError('Explicit completeness required')
        for row in rows:
            if not isinstance(row, list) or len(row) != len(types):
                raise ValueError('Row width does not match snapshot')
            if any(value is not None and name in unavailable for name, value in zip(types, row)):
                raise ValueError('An unqueried column cannot contain a data value')
            for value, kind in zip(row, types.values()):
                if value is None:
                    continue
                if kind in NUMERIC:
                    _number(value)
                elif kind in {'bool', 'boolean'}:
                    if type(value) is not bool:
                        raise ValueError('Boolean value required')
                elif not isinstance(value, str):
                    raise ValueError('Text or date values must be strings')
    pending = normalize_pending(pending,has_snapshot=snapshot is not None)
    _json(pending)
    scope = 'no_data' if snapshot is None else ('full' if snapshot['complete'] else 'partial')
    positions = {col['name']: i for i, col in enumerate((snapshot or {}).get('columns', []))}
    columns = spec['columns']
    projected = [[row[positions[col['name']]] for col in columns] for row in rows]
    table = '<table><thead><tr>' + ''.join(f'<th>{_escape(col["label"])}{(" (" + _escape(col["unit"]) + ")") if col.get("unit") else ""}</th>' for col in columns) + '</tr></thead><tbody>'
    table += ''.join('<tr>' + ''.join('<td>未取数</td>' if col['name'] in unavailable else
        f'<td>{_escape(_display(value, col,types.get(col["name"])))}</td>' for value, col in zip(row, columns))
        + '</tr>' for row in projected) + '</tbody></table>'
    status = '无实际数据可展示' if snapshot is None else ('结果为空' if not rows else f'记录数：{len(rows)}')
    if scope == 'partial':
        status += '；结果不完整，不能作为全量报表'
    if unavailable:
        status += '；'+str(len(unavailable))+' 列未取数'
    provenance = {key: (snapshot or {}).get(key) for key in ('source_id', 'executed_at', 'query_sha256', 'parameters_sha256')}
    scope_labels={'full':'数据快照','partial':'部分数据 · 待核对','no_data':'尚未取得数据'}
    warning_list=''.join('<li>'+_escape(item if isinstance(item,str) else _json(item))+'</li>' for item in pending)
    warnings=f'<details class="warnings"><summary>待确认事项 · {len(pending)} 项</summary><ul>{warning_list}</ul></details>' if pending else ''
    execution_label=('尚未取得数据快照' if snapshot is None else '静态快照 · 执行时点：'+_escape(provenance['executed_at'] or '未知'))
    body = (f'<header class="report-header"><span class="brand">D <b>DataBoat</b></span><span class="status-pill">{scope_labels[scope]}</span></header>'
        f'<section class="report-intro"><span class="eyebrow">REPORT WORKSPACE</span><h1>{_escape(spec["title"])}</h1>'
        f'<p class="muted">{execution_label} · 业务验收：待审核</p></section>'
        f'<section class="report-card"><div class="card-heading"><div><h2>报表数据</h2><p class="muted">{status}</p></div><a class="download" href="data.csv" download>下载 CSV ↗</a></div>'
        f'{warnings}<div class="query-bar"><label for="snapshot-filter">查询当前快照</label><input id="snapshot-filter" type="search" autocomplete="off" placeholder="输入关键词，筛选报表记录"></div>'
        f'<p id="filter-count" role="status" aria-live="polite" class="muted"></p><div class="table-wrap">{table}</div><div class="pager" hidden><button id="prev">上一页</button><span id="page"></span><button id="next">下一页</button></div></section>'
        +_charts(spec,rows,positions)+f'<details class="provenance"><summary>数据范围与取数依据</summary><pre>{_escape(_json(spec.get("scope",{})))}</pre><pre>{_escape(_json(provenance))}</pre></details>'
        '<footer>分页与查询仅作用于当前快照；刷新数据需回工作台重新取数。下载与图表保留完整快照。</footer>')
    assets = Path(__file__).parent / 'assets'
    if 'query_fields' in spec:
        allowed=set(spec['query_fields'])
        options='<option value="">全部字段</option>'+''.join(f'<option value="{i}">{_escape(c["label"])}</option>' for i,c in enumerate(columns) if c['name'] in allowed)
        body=body.replace('<input id="snapshot-filter"',f'<select id="query-column" aria-label="查询字段">{options}</select><button id="query-submit" type="button">查询</button><input id="snapshot-filter"')
    page = (assets / 'report.html').read_text(encoding='utf-8').replace('<title>静态报表</title>','<title>'+_escape(spec['title'])+' · DataBoat</title>').replace('{{BODY}}', body)
    csv_stream = io.StringIO(newline='')
    writer = csv.writer(csv_stream)
    writer.writerow([_csv_cell(col['label']) for col in columns])
    writer.writerows([[_csv_cell(value) for value in row] for row in projected])
    public_snapshot = None if snapshot is None else {**snapshot, 'columns': [{'name': col['name'], 'type': snapshot['columns'][positions[col['name']]]['type']} for col in columns], 'rows': projected}
    files = {'index.html': page.encode('utf-8'), 'data.csv': ('\ufeff'+csv_stream.getvalue()).encode('utf-8'), 'presentation.json': _json(spec).encode('utf-8'), 'data.json': _json(public_snapshot).encode('utf-8'), 'pending.json': _json(pending).encode('utf-8')}
    for name in ('report.css', 'report.js'):
        files[name] = (assets / name).read_bytes()
    manifest = {'schema_version': 1, 'report_id': spec.get('report_id'), 'revision_id': spec.get('revision_id'), 'delivery_scope': scope, 'business_acceptance': 'pending', 'row_count': len(rows), 'provenance': provenance, 'artifacts': {name: hashlib.sha256(data).hexdigest() for name, data in sorted(files.items())}}
    manifest['bundle_sha256'] = hashlib.sha256(_json(manifest).encode('utf-8')).hexdigest()
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    for name, data in files.items():
        (output / name).write_bytes(data)
    (output / 'manifest.json').write_text(_json(manifest), encoding='utf-8')
    return manifest


BUNDLE_ARTIFACTS = frozenset({'index.html', 'report.css', 'report.js', 'data.csv',
                             'data.json', 'presentation.json', 'pending.json'})


def validate_report_bundle(path: Path) -> dict:
    """Verify fixed bundle structure, manifest hash, paths, and artifact bytes.

    This verifies integrity, not the authenticity of business approval. Callers
    retaining a trusted receipt should also compare its pinned bundle SHA.
    """
    try:
        root = Path(path).resolve(strict=True)
        manifest_path = (root / 'manifest.json').resolve(strict=True)
        if manifest_path.parent != root:
            raise ValueError('Manifest path escapes bundle directory')
        manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
        expected_keys = {'schema_version', 'report_id', 'revision_id', 'delivery_scope',
                         'business_acceptance', 'row_count', 'provenance', 'artifacts', 'bundle_sha256'}
        if not isinstance(manifest, dict) or set(manifest) != expected_keys:
            raise ValueError('Unexpected bundle manifest fields')
        if type(manifest['schema_version']) is not int or manifest['schema_version'] != 1:
            raise ValueError('Unsupported bundle version')
        unsigned = {key:value for key,value in manifest.items() if key != 'bundle_sha256'}
        if hashlib.sha256(_json(unsigned).encode('utf-8')).hexdigest() != manifest['bundle_sha256']:
            raise ValueError('Bundle manifest fingerprint mismatch')
        artifacts = manifest['artifacts']
        if not isinstance(artifacts, dict) or set(artifacts) != BUNDLE_ARTIFACTS:
            raise ValueError('Unexpected bundle artifact set')
        for name, expected in artifacts.items():
            resolved = (root / name).resolve(strict=True)
            if resolved.parent != root or not resolved.is_file():
                raise ValueError('Bundle artifact escapes approved directory')
            if hashlib.sha256(resolved.read_bytes()).hexdigest() != expected:
                raise ValueError('Bundle artifact fingerprint mismatch')
        return manifest
    except (OSError, TypeError, KeyError, UnicodeError) as exc:
        raise ValueError('Invalid report bundle') from exc
