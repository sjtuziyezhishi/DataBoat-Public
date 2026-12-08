"""Explicit live API smoke test. System-test field choices are NOT business approval.

Private job: base_url, username, password_file, workbook, profile_id, field_ids,
run_id, receipt. Requires --live; uses the normal upload/queue/review APIs.
"""
import argparse
import base64
import html
import json
import re
import time
import urllib.request
from pathlib import Path


def verify_retrieval(snapshot,field_ids,minimum_rows=1,*,expected='all_columns'):
    if (not isinstance(snapshot,dict) or not snapshot.get('executed_at') or not snapshot.get('source_id')
            or not re.fullmatch('[0-9a-f]{64}',snapshot.get('query_sha256',''))):
        raise ValueError('A real query snapshot with execution provenance is required')
    if [c['name'] for c in snapshot['columns']]!=field_ids:
        raise ValueError('Actual query columns differ from requested fields')
    rows=snapshot['rows']
    if type(minimum_rows) is not int or minimum_rows<0 or len(rows)<minimum_rows:
        raise ValueError('Actual database result has fewer rows than required for this test')
    if any(not isinstance(row,list) or len(row)!=len(field_ids) for row in rows):raise ValueError('Invalid result width')
    missing=snapshot.get('unretrieved_columns',[])
    if (not isinstance(missing,list) or any(not isinstance(field,str) or field not in field_ids for field in missing)
            or len(set(missing))!=len(missing)):
        raise ValueError('Invalid unretrieved columns')
    if expected=='all_columns':
        if missing:raise ValueError('Requested columns were not retrieved')
    elif expected=='partial_columns':
        if not missing or len(missing)==len(field_ids) or snapshot.get('complete') is not False:
            raise ValueError('A proper subset of the requested columns must be retrieved')
        positions=[field_ids.index(field) for field in missing]
        if any(row[index] is not None for row in rows for index in positions):
            raise ValueError('An unretrieved column cannot have a data value')
    else:
        raise ValueError('Unknown expected retrieval mode')
    return {'row_count':len(rows),'executed_at':snapshot['executed_at'],'query_sha256':snapshot['query_sha256'],
            'source_id':snapshot['source_id'],'retrieved_columns':len(field_ids)-len(missing),'unretrieved_columns':missing}


def select_reference(field, choices, registered):
    key=field['field_id']
    if key in choices:
        ref=choices[key]
    else:
        ref=next((option['ref_id'] for option in field['alternatives']
                  if option.get('recommendation_origin')=='agent' and option['ref_id'] in registered),None)
    if ref not in registered:
        raise ValueError('No selectable registered physical mapping for '+key)
    return ref


def run(job):
    base=job['base_url'].rstrip('/');transport=job.get('transport_url',base).rstrip('/');cookie='';csrf='';deadline=time.monotonic()+900
    expected=job.get('expected_retrieval','all_columns' if job.get('require_real_data',True) else 'html_only')
    if expected not in {'all_columns','partial_columns','html_only'}:raise ValueError('Unknown expected retrieval mode')
    receipt=Path(job['receipt']);progress={'run_id':job['run_id'],'business_approval':False}
    def save(stage,**values):
        progress.update(stage=stage,**values)
        receipt.parent.mkdir(parents=True,exist_ok=True)
        receipt.write_text(json.dumps(progress,ensure_ascii=True,indent=2),encoding='utf8')
    def request(path,body=None,raw=False):
        req=urllib.request.Request(transport+path,data=None if body is None else json.dumps(body).encode(),
            headers={'Origin':base,'Cookie':cookie,'X-CSRF-Token':csrf,'Content-Type':'application/json','Cache-Control':'no-cache'})
        with opener.open(req,timeout=30) as response:
            payload=response.read()
            return (payload if raw else json.loads(payload)),response.headers
    def detail():return request('/api/tasks/'+progress['task_id'])[0]
    def settled():
        while time.monotonic()<deadline:
            d=detail()
            if d['status'] not in {'queued','running'}:return d
            time.sleep(2)
        raise TimeoutError('Live portal smoke test exceeded bounded deadline')
    # Share the same no-redirect rule as the read-only inspector.
    from inspect_html_report import NoRedirect
    opener=urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect())
    try:
        _,headers=request('/api/login',{'username':job['username'],'password':Path(job['password_file']).read_text().strip()})
        cookie=headers['Set-Cookie'].split(';')[0];session,_=request('/api/session');csrf=session['csrf']
        workbook=Path(job['workbook'])
        imported,_=request('/api/import-excel',{'filename':workbook.name,'content_base64':base64.b64encode(workbook.read_bytes()).decode()})
        sheet=next(s for s in imported['sheets'] if s['name']==job.get('sheet',imported['sheets'][0]['name']))
        fields=[f for f in sheet['fields'] if f['id'] in job['field_ids']]
        assert len(fields)==len(job['field_ids'])>0
        task,_=request('/api/tasks',{'profile_id':job['profile_id'],'title':'SYSTEM_TEST · '+job.get('title',workbook.stem),
            'grain':job.get('grain','明细记录'),'fields':fields,'notes':job.get('requirement_notes','SYSTEM_TEST 自动链路验证；不是公司最终业务验收。 '+job.get('notes','')),
            'excel_import':{'filename':imported['filename'],'sha256':imported['sha256'],'sheet':sheet['name'],
                            'field_ids':job['field_ids'],'query_fields':job['field_ids'][:1]},
            **({'parent_id':job['parent_id']} if job.get('parent_id') else {}),
            'idempotency_key':job['run_id']})
        save('waiting_recommendations',task_id=task['id'],import_sha256=imported['sha256'],field_count=len(fields))
        d=settled()
        if not (d.get('candidate') or {}).get('field_recommendation') and d['status']=='unknown_generation':
            # Explicit bounded retry through the normal service; the server
            # decides whether the prior pure ranking failure is recoverable.
            save('retrying_recommendations',ranking_retry=1)
            request('/api/tasks/'+task['id']+'/prepare',{});d=settled()
        ranking=(d.get('candidate') or {}).get('field_recommendation')
        if not ranking or ranking.get('origin')!='agent':raise RuntimeError('Agent recommendations incomplete; original attempt retained')
        assert [f['id'] for f in d['requirement']['fields']]==[f['id'] for f in fields]
        save('validating_candidate')
        registered={option['ref_id'] for option in d['candidate']['column_options']}
        choices=job.get('field_choices',{})
        references={f['field_id']:select_reference(f,choices,registered) for f in d['candidate']['fields']}
        save('saving_fields')
        saved=0
        for f in d['candidate']['fields']:
            answer,_=request('/api/tasks/'+task['id']+'/answer',{'candidate_sha256':d['candidate']['sha256'],
                'field_id':f['field_id'],'ref_id':references[f['field_id']],'decision':'accepted',
                'notes':'SYSTEM_TEST: exercise delivery only; not business validation',
                'idempotency_key':job['run_id']+':field:'+f['field_id']})
            assert answer['saved'];saved+=1
        assert detail()['field_selection']['complete']
        save('preparing_plan',saved_fields=saved)
        if job.get('prepare_before_generate',True):
            request('/api/tasks/'+task['id']+'/prepare',{});planned=settled()
        else:
            # Exercise the actual generate API without a browser-owned prepare.
            planned=detail()
        save('generating_html',plan_state=planned['status'])
        # Exactly the UI contract: regardless of plan outcome, request delivery.
        request('/api/tasks/'+task['id']+'/generate',{});d=settled()
        assert d['status']=='html_ready' and d['report_url']
        page,_=request(d['report_url'],raw=True);text=html.unescape(page.decode('utf8'))
        assert all(f['label'] in text for f in fields)
        # Reopening the task verifies persistence, not only the POST response.
        again=detail();assert again['field_selection']['complete'] and again['bundle_sha256']==d['bundle_sha256']
        retrieval=None
        if expected!='html_only':
            assert not d.get('synthetic')
            snapshot,_=request('/report/'+task['id']+'/data.json')
            retrieval=verify_retrieval(snapshot,[f['id'] for f in fields],job.get('minimum_rows',1),expected=expected)
            okay={'all_columns':{'rows_available','query_executed_empty'},
                  'partial_columns':{'partial_columns_available','partial_columns_empty'}}
            if d.get('retrieval_status') not in okay[expected] or d.get('row_count') != retrieval['row_count']:
                raise ValueError('Task retrieval status does not agree with the execution snapshot')
        acceptance={'html_only':'html_delivery_only','all_columns':'real_data_verified',
                    'partial_columns':'partial_data_verified'}[expected]
        save('complete',html_url=base+d['report_url'],headers_verified=len(fields),delivery_scope=d['delivery_scope'],
             bundle_sha256=d['bundle_sha256'],warning_delivery=d.get('warning_delivery',False),retrieval=retrieval,
             retrieval_status=d.get('retrieval_status'),observed_rows=d.get('row_count'),
             acceptance=acceptance)
        return progress
    except Exception as exc:
        save('failed',failed_stage=progress.get('stage','login_or_upload'),error_type=type(exc).__name__)
        raise
    finally:
        if csrf:
            try:request('/api/logout',{})
            except (OSError, ValueError):pass


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--job',required=True);parser.add_argument('--live',action='store_true')
    args=parser.parse_args()
    if not args.live:parser.error('--live is required: this creates an explicitly marked test task and calls the model')
    print(json.dumps(run(json.loads(Path(args.job).read_text(encoding='utf-8-sig'))),ensure_ascii=False))
