import base64
import json
import re
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import pytest
from report_agent.requirements.contracts import artifact_hash
from report_agent.requirements.review_site import create_requirement_handler


def candidate(tmp_path):
    item = dict(report_id='r', revision_id='v1', requirement_sha256='a'*64, alternatives=[{'label': '<script>evil</script>'}], questions=[{'question_id': 'report-finance', 'revision': 1, 'role': 'finance', 'scope': 'report'}, {'question_id': 'report-it', 'revision': 1, 'role': 'it', 'scope': 'report'}])
    item['sha256'] = artifact_hash(item)
    path = tmp_path/'candidate.json'
    path.write_text(json.dumps(item), encoding='utf-8')
    return path, item


def request(server, path='/', payload=None, auth=True, origin=None):
    url = f'http://127.0.0.1:{server.server_port}'
    headers = {'Authorization': 'Basic '+base64.b64encode(b'user:password').decode()} if auth else {}
    if origin:
        headers['Origin'] = origin
    if payload is not None:
        headers['Content-Type'] = 'application/json'
    req = urllib.request.Request(url+path, data=json.dumps(payload).encode() if payload is not None else None, headers=headers)
    try:
        with urllib.request.urlopen(req) as response:
            return response.status, response.read().decode()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode()


def start(handler):
    server = ThreadingHTTPServer(('127.0.0.1', 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def test_auth_bound_answer_and_persistence(tmp_path):
    path, item = candidate(tmp_path)
    db = tmp_path/'answers.sqlite'
    server = start(create_requirement_handler(path, db, 'user', 'password'))
    try:
        assert request(server, auth=False)[0] == 401
        status, html = request(server)
        assert status == 200 and '<script>evil' not in html and '&lt;script&gt;' in html
        token = re.search('name="csrf_token" value="([^"]+)"', html).group(1)
        payload = dict(csrf_token=token, report_id='r', revision_id='v1', requirement_sha256='a'*64, candidate_sha256=item['sha256'], question_id='report-finance', question_revision=1, role='finance', scope=['report'], reviewer='test', decision='accepted', notes='合成反馈', idempotency_key='answer-1')
        assert request(server, '/answer', payload, origin='https://evil.invalid')[0] == 403
        assert request(server, '/answer', dict(payload, report_id='other'))[0] == 400
        assert request(server, '/answer', dict(payload, role='it'))[0] == 400
        assert request(server, '/answer', dict(payload, question_revision=2))[0] == 400
        assert request(server, '/answer', dict(payload, csrf_token='bad'))[0] == 403
        assert request(server, '/answer', payload)[0] == 200
        assert request(server, '/answer', payload)[0] == 200
        assert request(server, '/answer', dict(payload, decision='rejected'))[0] == 400
        assert '合成反馈' in request(server)[1]
        assert request(server, '/../../candidate.json')[0] == 404
    finally:
        server.shutdown(); server.server_close()
    server = start(create_requirement_handler(path, db, 'user', 'password'))
    try:
        assert '合成反馈' in request(server)[1]
    finally:
        server.shutdown(); server.server_close()


def test_bad_candidate_fingerprint(tmp_path):
    path, item = candidate(tmp_path)
    item['report_id'] = 'changed'
    path.write_text(json.dumps(item), encoding='utf-8')
    with pytest.raises(ValueError):
        create_requirement_handler(path, tmp_path/'db', 'user', 'password')



def test_browser_form_and_private_metadata_filter(tmp_path):
    from urllib.parse import urlencode
    path, item = candidate(tmp_path)
    item['alternatives'][0]['connection_string'] = 'private-connection-value'
    item['sha256'] = artifact_hash(item)
    path.write_text(json.dumps(item), encoding='utf-8')
    server = start(create_requirement_handler(path, tmp_path/'db', 'user', 'password'))
    try:
        status, html = request(server)
        assert status == 200 and 'private-connection-value' not in html
        assert html.count('<form ') == 2
        token = re.search('name="csrf_token" value="([^"]+)"', html).group(1)
        payload = dict(csrf_token=token, report_id='r', revision_id='v1', requirement_sha256='a'*64, candidate_sha256=item['sha256'], question_id='report-it', question_revision='1', role='it', scope='report', reviewer='IT reviewer', decision='needs_explanation', notes='browser form saved', idempotency_key='browser-1')
        url = f'http://127.0.0.1:{server.server_port}/answer'
        req = urllib.request.Request(url, data=urlencode(payload).encode(), headers={'Authorization':'Basic '+base64.b64encode(b'user:password').decode(), 'Content-Type':'application/x-www-form-urlencoded'})
        with urllib.request.urlopen(req) as response:
            assert response.status == 200
        assert 'browser form saved' in request(server)[1]
        assert request(server, '/answer', dict(payload, question_revision=1, scope=['report'], candidate_sha256='b'*64))[0] == 400
    finally:
        server.shutdown(); server.server_close()


def test_it_sees_frozen_query_scope_without_registry_secrets(tmp_path):
    path, item = candidate(tmp_path)
    item['query_contract'] = {'source': {'table': 'dbo.Orders', 'alias': 'o'}, 'source_id': 'synthetic', 'database': 'Synthetic', 'columns': [{'name': 'amount', 'type': 'decimal'}], 'projection_expressions': {'amount': 'o.Amount'}, 'required_predicates': ["o.Org = '<selected-organization>'"], 'required_joins': [], 'parameters': {'org': {'type': 'text'}}, 'resources': [{'provenance': 'do-not-show-registry-provenance'}]}
    item['sha256'] = artifact_hash(item)
    path.write_text(json.dumps(item), encoding='utf-8')
    server = start(create_requirement_handler(path, tmp_path/'db', 'user', 'password'))
    try:
        html = request(server)[1]
        assert '&lt;selected-organization&gt;' in html
        assert 'o.Amount' in html and 'dbo.Orders' in html
        assert 'do-not-show-registry-provenance' not in html
    finally:
        server.shutdown(); server.server_close()


def test_explicit_bundle_preview_integrity_and_path_boundary(tmp_path):
    from report_agent.presentation import render_report
    path, item = candidate(tmp_path)
    bundle = tmp_path/'bundle'
    render_report({'title':'synthetic report', 'columns':[{'name':'a','label':'A'}], 'scope':{}}, None, bundle)
    handler = create_requirement_handler(path, tmp_path/'db', 'user', 'password', bundle_path=bundle)
    server = start(handler)
    try:
        assert request(server, '/report/')[0] == 200
        assert 'synthetic report' in request(server, '/report/')[1]
        assert request(server, '/report/../candidate.json')[0] == 404
        assert request(server, '/report/%2e%2e/candidate.json')[0] == 404
    finally:
        server.shutdown(); server.server_close()
    (bundle/'index.html').write_text('tampered', encoding='utf-8')
    with pytest.raises(ValueError):
        create_requirement_handler(path, tmp_path/'db', 'user', 'password', bundle_path=bundle)


def test_role_credentials_cannot_impersonate_it_or_reviewer(tmp_path):
    path, item = candidate(tmp_path)
    accounts = {'user': {'password':'password','role':'finance','reviewer':'Bound Finance Reviewer'}}
    server = start(create_requirement_handler(path, tmp_path/'db', role_accounts=accounts))
    try:
        html = request(server)[1]
        token = re.search('name="csrf_token" value="([^"]+)"', html).group(1)
        payload = dict(csrf_token=token, report_id='r', revision_id='v1', requirement_sha256='a'*64, candidate_sha256=item['sha256'], question_id='report-it', question_revision=1, role='it', scope=['report'], reviewer='Bound Finance Reviewer', decision='accepted', notes='test', idempotency_key='role-1')
        assert request(server, '/answer', payload)[0] == 403
        payload.update(question_id='report-finance',role='finance',reviewer='Impersonated IT')
        assert request(server, '/answer', payload)[0] == 403
        payload['reviewer'] = 'Bound Finance Reviewer'
        assert request(server, '/answer', payload)[0] == 200
    finally:
        server.shutdown(); server.server_close()


def test_finance_sees_actual_bound_parameter_values_and_unresolved_planning(tmp_path):
    path,item=candidate(tmp_path)
    item['parameter_values']={'org':'ACTUAL-ORG'}
    item['scope_bindings']={'org':'organization'}
    item['planning_pending']=['Unresolved business mapping']
    item['sha256']=artifact_hash(item);path.write_text(json.dumps(item),encoding='utf8')
    server=start(create_requirement_handler(path,tmp_path/'db',role_accounts={
        'user':{'password':'password','role':'finance','reviewer':'Finance'}}))
    try:
        page=request(server)[1]
        assert 'ACTUAL-ORG' in page and 'organization' in page
        assert 'Unresolved business mapping' in page
    finally:
        server.shutdown();server.server_close()
