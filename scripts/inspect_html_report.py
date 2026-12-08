"""Inspect or regenerate a DataBoat report through its authenticated HTTP API."""
import argparse
import hashlib
import http.cookiejar
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import sys
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class ReportTable(HTMLParser):
    """Read the same rendered cell text used by the workbench's snapshot search."""
    def __init__(self):
        super().__init__()
        self.rows = []
        self.cells = None
        self.cell = None

    def handle_starttag(self, tag, attrs):
        if tag == 'tr':
            self.cells = []
        if tag == 'td' and self.cells is not None:
            self.cell = []

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.append(data)

    def handle_endtag(self, tag):
        if tag == 'td' and self.cell is not None:
            self.cells.append(''.join(self.cell))
            self.cell = None
        if tag == 'tr' and self.cells:
            self.rows.append(self.cells)
            self.cells = None


def run(job, *, keyword=None, field=None, regenerate=False, expect_rows=0):
    origin = job['base_url'].rstrip('/')
    url = urlsplit(origin)
    if url.scheme != 'https' or not url.hostname or any((url.username,url.password,url.path,url.query,url.fragment)):
        raise ValueError('Specify the workbench HTTPS origin')
    transport = job.get('transport_url', origin).rstrip('/')
    loopback = urlsplit(transport)
    if transport != origin and (loopback.scheme != 'http' or loopback.hostname != '127.0.0.1'
            or any((loopback.username,loopback.password,loopback.path,loopback.query,loopback.fragment))):
        raise ValueError('A transport override may use only the workbench server loopback')
    task = job['task_id']
    if not re.fullmatch('[0-9a-f]{32}', task):
        raise ValueError('Invalid task ID')
    detail_path = '/api/tasks/'+task
    bundle_path = '/report/'+task+'/'
    policy = http.cookiejar.DefaultCookiePolicy(secure_protocols=('https','http') if transport!=origin else ('https',))
    cookies = http.cookiejar.CookieJar(policy=policy)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect(),
                                         urllib.request.HTTPCookieProcessor(cookies))
    csrf = ''

    def request(path, body=None, *, expected=200):
        headers = {'User-Agent': 'DataBoat API verification','Cache-Control':'no-cache'}
        if body is not None:
            headers.update({'Content-Type':'application/json','Origin':origin,'X-CSRF-Token':csrf})
        req = urllib.request.Request(transport+path, data=json.dumps(body).encode() if body is not None else None,
                                     headers=headers)
        attempts = 3 if body is None else 1
        for attempt in range(attempts):
            try:
                with opener.open(req,timeout=12) as resp:
                    if resp.status != expected:
                        raise RuntimeError(f'Expected HTTP {expected}, received {resp.status} at {path}')
                    return resp.read()
            except urllib.error.HTTPError as exc:
                if exc.code == expected:
                    return b''
                if exc.code not in {501,502,503,504} or attempt+1 == attempts:
                    raise RuntimeError(f'HTTP {exc.code} at {path}') from None
            except (urllib.error.URLError, TimeoutError):
                if attempt+1 == attempts:
                    raise
            time.sleep(.5 * (attempt+1))

    request(detail_path,expected=401)
    request(bundle_path+'index.html',expected=401)
    login = json.loads(request('/api/login', {'username':job['username'],
        'password':Path(job['password_file']).read_text(encoding='utf8').strip()}))
    if not login.get('ok'):
        raise RuntimeError('Login was not accepted')
    csrf = json.loads(request('/api/session'))['csrf']
    try:
        detail = json.loads(request(detail_path))
        if regenerate:
            request(detail_path+'/generate', {},expected=202)
            deadline = time.monotonic()+600
            while time.monotonic()<deadline:
                detail = json.loads(request(detail_path))
                if detail['status'] not in {'queued','running'}:
                    break
                time.sleep(2)
            else:
                raise TimeoutError('Generation still running; use the same task ID to inspect later')
        latest = detail.get('retrieval_status')
        reply = {'task_id': task,'status':latest,'rows':detail.get('row_count'), 'executed_at':detail.get('executed_at'),
                 'diagnostic':(detail.get('retrieval_diagnostic') or {}).get('code'),
                 'unretrieved_columns':detail.get('unretrieved_columns',[])}
        if not detail.get('report_url'):
            if expect_rows:
                raise RuntimeError('No published report snapshot')
            return reply
        if detail['report_url'] != bundle_path+'index.html':
            raise RuntimeError('Report URL does not match the task')
        manifest = json.loads(request(bundle_path+'manifest.json'))
        if manifest['bundle_sha256'] != detail.get('bundle_sha256'):
            raise RuntimeError('Report changed during verification')
        assets = {filename:request(bundle_path+filename) for filename in ('index.html','data.json','pending.json')}
        if any(hashlib.sha256(body).hexdigest()!=manifest['artifacts'][name] for name,body in assets.items()):
            raise RuntimeError('Report files are not the expected immutable bundle')
        snapshot = json.loads(assets['data.json'])
        pending = json.loads(assets['pending.json'])
        if pending != detail.get('pending',[]):
            raise RuntimeError('Worktable and report warnings differ')
        table = ReportTable()
        table.feed(assets['index.html'].decode('utf8'))
        rows = (snapshot or {}).get('rows',[])
        if len(table.rows) != len(rows) or len(rows) != reply['rows']:
            raise RuntimeError('Row count differs between HTML, snapshot and task API')
        if expect_rows and (not snapshot or not snapshot.get('executed_at') or not snapshot.get('source_id')
                            or not re.fullmatch('[0-9a-f]{64}',snapshot.get('query_sha256','')) or len(rows)<expect_rows):
            raise RuntimeError('Expected real result rows with execution provenance')
        index = None
        if field is not None:
            ids = [item['name'] for item in json.loads(request(bundle_path+'presentation.json'))['columns']]
            if field not in ids:
                raise ValueError('Filter field ID is outside the report')
            index = ids.index(field)
        if keyword is not None:
            term = keyword.lower()
            reply['matches'] = sum(term in (row[index] if index is not None else ''.join(row)).lower()
                                   for row in table.rows)
        return {**reply, 'bundle_sha256':manifest['bundle_sha256'], 'warning_count':len(pending)}
    finally:
        active_error = sys.exc_info()[0] is not None
        try:
            request('/api/logout',{})
        except (OSError, RuntimeError):
            if not active_error:
                raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--job',type=Path,required=True,help='Private JSON: base_url, task_id, username, password_file')
    parser.add_argument('--keyword',help='Search the authenticated report snapshot, like the browser')
    parser.add_argument('--field',help='An optional report field ID to filter')
    parser.add_argument('--expect-rows',type=int,default=0)
    parser.add_argument('--regenerate',action='store_true',help='Explicitly enqueue generation through the normal workbench API')
    args = parser.parse_args()
    if args.expect_rows < 0:
        parser.error('--expect-rows must be non-negative')
    job = json.loads(args.job.read_text(encoding='utf-8-sig'))
    print(json.dumps(run(job,keyword=args.keyword,field=args.field,regenerate=args.regenerate,
                         expect_rows=args.expect_rows),ensure_ascii=False))


if __name__=='__main__':
    main()
