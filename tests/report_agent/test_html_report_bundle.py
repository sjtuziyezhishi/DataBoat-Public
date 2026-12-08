from decimal import Decimal
import csv
import hashlib
import json
import pytest
from report_agent.presentation import render_report


def spec():
    return {'title': '<script>alert(1)</script>', 'columns': [{'name': 'label', 'label': '名称'}, {'name': 'amount', 'label': '金额', 'decimals': 2}], 'charts': [{'kind': 'bar', 'dimension': 'label', 'metric': 'amount'}], 'scope': {'organization': '合成组织'}}


def snapshot(rows=None, complete=True):
    return {'columns': [{'name': 'label', 'type': 'string'}, {'name': 'amount', 'type': 'decimal'}], 'rows': rows if rows is not None else [['<img onerror=alert(1)>', Decimal('9007199254740993.125')], ['=SUM(A1)', None], ['负数', Decimal('-2.50')]], 'complete': complete, 'query_sha256': 'a'*64, 'parameters_sha256': 'b'*64, 'executed_at': None, 'source_id': 'synthetic'}


def test_safe_exact_offline_bundle(tmp_path):
    manifest = render_report(spec(), snapshot(), tmp_path)
    html = (tmp_path / 'index.html').read_text(encoding='utf-8')
    assert '<script>alert' not in html and '<img onerror' not in html
    assert '&lt;script&gt;' in html and '9007199254740993.13' in html
    assert '未知' in html and 'NULL' in html
    assert 'https://' not in html and 'data.csv' in html
    rows = list(csv.reader((tmp_path / 'data.csv').open(encoding='utf-8-sig', newline='')))
    assert rows[1][1] == '9007199254740993.125'
    assert rows[2] == ["'=SUM(A1)", '']
    assert manifest['delivery_scope'] == 'full'
    for path, sha in manifest['artifacts'].items():
        assert hashlib.sha256((tmp_path / path).read_bytes()).hexdigest() == sha
    assert json.loads((tmp_path / 'manifest.json').read_text(encoding='utf-8')) == manifest
    again = render_report(spec(), snapshot(), tmp_path / 'again')
    assert again == manifest


def test_default_numeric_display_is_plain_exact_without_changing_raw_data(tmp_path):
    s=spec();s['columns'][1].pop('decimals');s['charts']=[]
    raw=[['000001.000', '0E-9'],['code','0.940000000'],['other','9007199254740993.000000001'],['small','1E-9'],['empty',None]]
    render_report(s,snapshot(raw),tmp_path)
    page=(tmp_path/'index.html').read_text(encoding='utf8')
    assert '<td>0</td>' in page and '<td>0.94</td>' in page
    assert '<td>9007199254740993.000000001</td>' in page
    assert '<td>0.000000001</td>' in page and '<td>000001.000</td>' in page
    assert '<td>NULL</td>' in page
    assert json.loads((tmp_path/'data.json').read_text(encoding='utf8'))['rows']==raw
    assert list(csv.reader((tmp_path/'data.csv').open(encoding='utf-8-sig')))[1][1]=='0E-9'


@pytest.mark.parametrize('data,expected', [(None, 'no_data'), (snapshot([], True), 'full'), (snapshot([], False), 'partial')])
def test_no_data_and_completeness(tmp_path, data, expected):
    manifest = render_report(spec(), data, tmp_path, pending=['待确认日期'])
    html = (tmp_path / 'index.html').read_text(encoding='utf-8')
    assert manifest['delivery_scope'] == expected
    assert '待确认日期' in html
    assert ('无实际数据可展示' if data is None else '结果为空') in html
    if expected == 'partial':
        assert '不完整' in html


@pytest.mark.parametrize('change', [lambda s: s.update(javascript='evil'), lambda s: s['columns'][0].update(name='missing'), lambda s: s['columns'][1].update(decimals=-1), lambda s: s['charts'][0].update(kind='pie'), lambda s: s['charts'][0].update(metric='label')])
def test_reject_spec(tmp_path, change):
    s = spec()
    change(s)
    with pytest.raises(ValueError):
        render_report(s, snapshot(), tmp_path)


@pytest.mark.parametrize('change', [lambda d: d['rows'][0].append('extra'), lambda d: d['rows'][0].__setitem__(1, 1.2), lambda d: d['columns'][1].update(type='object'), lambda d: d.update(complete='yes')])
def test_reject_invalid_snapshot(tmp_path, change):
    d = snapshot()
    change(d)
    with pytest.raises(ValueError):
        render_report(spec(), d, tmp_path)


def test_chart_does_not_aggregate_mixed_currencies(tmp_path):
    s = spec()
    s['columns'].append({'name': 'currency', 'label': '币种'})
    d = snapshot([['A', Decimal('1'), 'CNY'], ['A', Decimal('2'), 'USD']])
    d['columns'].append({'name': 'currency', 'type': 'string'})
    render_report(s, d, tmp_path)
    html = (tmp_path / 'index.html').read_text(encoding='utf-8')
    assert 'data-value="1"' in html and 'data-value="2"' in html
    assert 'data-value="3"' not in html


def test_full_export_preserves_all_pages(tmp_path):
    rows = [[str(i), Decimal(i)] for i in range(123)]
    manifest = render_report(spec(), snapshot(rows), tmp_path)
    html = (tmp_path / 'index.html').read_text(encoding='utf-8')
    assert html.count('<tr>') == 124
    assert len(list(csv.reader((tmp_path / 'data.csv').open(encoding='utf-8-sig')))) == 124
    assert manifest['row_count'] == 123


def test_reject_unrecognized_snapshot_metadata(tmp_path):
    d = snapshot()
    d['password'] = 'not-a-real-secret'
    with pytest.raises(ValueError):
        render_report(spec(), d, tmp_path)


def test_hidden_snapshot_columns_never_exported(tmp_path):
    s = {'title':'visible only', 'columns':[{'name':'label','label':'Label'}], 'scope':{}}
    d = snapshot([['visible', Decimal('1'), 'PRIVATE_DETAIL_VALUE']])
    d['columns'].append({'name':'private_detail','type':'string'})
    manifest = render_report(s, d, tmp_path)
    for name in manifest['artifacts']:
        data = (tmp_path/name).read_bytes()
        assert b'PRIVATE_DETAIL_VALUE' not in data
        assert b'private_detail' not in data
    result = json.loads((tmp_path/'data.json').read_text(encoding='utf-8'))
    assert result['columns'] == [{'name':'label','type':'string'}]
    assert result['rows'] == [['visible']]


@pytest.mark.parametrize('tamper', ['empty_artifacts', 'changed_index', 'path_escape'])
def test_validate_bundle_rejects_tampering(tmp_path, tamper):
    from report_agent.presentation import validate_report_bundle
    render_report(spec(), snapshot(), tmp_path)
    manifest_path = tmp_path/'manifest.json'
    manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
    if tamper == 'changed_index':
        (tmp_path/'index.html').write_text('changed', encoding='utf-8')
    else:
        manifest['artifacts'] = {} if tamper == 'empty_artifacts' else {'../index.html':'a'*64}
        unsigned = {k:v for k,v in manifest.items() if k != 'bundle_sha256'}
        manifest['bundle_sha256'] = hashlib.sha256(json.dumps(unsigned,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest()
        manifest_path.write_text(json.dumps(manifest),encoding='utf-8')
    with pytest.raises(ValueError):
        validate_report_bundle(tmp_path)


def test_validate_bundle_accepts_original(tmp_path):
    from report_agent.presentation import validate_report_bundle
    manifest = render_report(spec(), snapshot(), tmp_path)
    assert validate_report_bundle(tmp_path) == manifest


def test_snapshot_filter_is_fixed_local_and_precedes_pagination(tmp_path):
    render_report(spec(), snapshot(), tmp_path)
    html = (tmp_path/'index.html').read_text(encoding='utf-8')
    js = (tmp_path/'report.js').read_text(encoding='utf-8-sig')
    assert 'id="snapshot-filter"' in html
    assert 'id="filter-count"' in html
    assert '当前快照' in html
    assert 'addEventListener(\'input\'' in js
    assert 'textContent' in js and 'includes' in js
    assert 'fetch(' not in js and 'XMLHttpRequest' not in js


def test_filter_paginates_only_matching_rows():
    import shutil
    import subprocess
    from pathlib import Path
    if not shutil.which('node'):
        pytest.skip('Node is optional for local DOM behavior verification')
    script = r'''
const fs = require('fs'), vm = require('vm'), assert = require('assert/strict');
const rows = Array.from({length:123}, (_,i) => ({textContent:i < 60 ? 'selected' : 'other', hidden:false}));
const elements = Object.fromEntries(['snapshot-filter','filter-count','prev','next','page'].map(id => [id, {value:'',events:{}, addEventListener(event, fn) {this.events[event]=fn;}}]));
const pager = {hidden:true};
const document = {querySelectorAll:() => rows, querySelector:() => pager, getElementById:id => elements[id]};
vm.runInNewContext(fs.readFileSync(process.argv[1], 'utf8'), {document});
assert.equal(rows.filter(row => !row.hidden).length,50);
elements.next.events.click();
assert.equal(rows.findIndex(row => !row.hidden),50);
elements['snapshot-filter'].value='selected';
elements['snapshot-filter'].events.input();
assert.equal(rows.findIndex(row => !row.hidden),0);
assert.equal(rows.filter(row => !row.hidden).length,50);
assert.equal(elements['filter-count'].textContent,'Current snapshot table: 60 / 123 rows');
elements.next.events.click();
assert.equal(rows.filter(row => !row.hidden).length,10);
elements['snapshot-filter'].value='no matching row';
elements['snapshot-filter'].events.input();
assert.equal(rows.filter(row => !row.hidden).length,0);
assert.equal(pager.hidden,true);
elements['snapshot-filter'].value='';
elements['snapshot-filter'].events.input();
assert.equal(rows.filter(row => !row.hidden).length,50);
'''
    asset = Path(__file__).resolve().parents[2]/'report_agent'/'presentation'/'assets'/'report.js'
    result = subprocess.run(['node','-e',script,str(asset)], capture_output=True,text=True,timeout=10)
    assert result.returncode == 0, result.stderr
