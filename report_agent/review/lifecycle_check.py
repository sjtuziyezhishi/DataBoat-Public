"""Isolated three-round rehearsal using real CLI/HTTP boundaries, not enterprise data."""
from contextlib import closing
import hashlib
import http.cookiejar
import json
import os
from pathlib import Path
import secrets
import socket
import sqlite3
import subprocess
import sys
import time
import urllib.parse
import urllib.request

REPO=Path(__file__).resolve().parents[2]


def _require(condition,message):
    if not condition:raise RuntimeError(message)


def verify_lifecycle(output):
    root=Path(output).resolve()
    if root.exists():raise ValueError('Rehearsal output already exists')
    root.mkdir(parents=True,mode=0o700)

    def write(path,value):
        path.write_text(json.dumps(value,ensure_ascii=False,indent=2),encoding='utf8')

    def run(script,*args):
        process=subprocess.run([sys.executable,str(REPO/'scripts'/script),*map(str,args)],
            stdin=subprocess.DEVNULL,capture_output=True,text=True,encoding='utf8',timeout=60,
            env={**os.environ,'PYTHONIOENCODING':'utf-8'})
        if process.returncode:raise RuntimeError('Rehearsal CLI failed: '+script+'; '+process.stderr[-1000:])
        return json.loads(process.stdout)

    database=root/'opinions.sqlite3';runtime=root/'runtime.json'
    credentials={'username':'synthetic-reviewer','password':secrets.token_urlsafe(24)}
    write(runtime,{'REVIEW_DB':str(database),'REVIEW_USER':credentials['username'],
                   'REVIEW_PASSWORD':credentials['password'],'REVIEW_SECRET':secrets.token_urlsafe(32)})
    archive=root/'archive';registry=root/'sources.json';last_sha=None;rounds=[]
    question={'title':'Synthetic marker change','current':'SYNTHETIC ONLY: next marker must be 2',
              'finance':'Synthetic fixture','it':'Synthetic fixture','locations':['No enterprise database']}
    for number in (1,2,3):
        folder=root/('round-'+str(number));folder.mkdir()
        candidate=folder/'candidate.cpt';content=('<Synthetic marker="'+str(number)+'"/>').encode()
        candidate.write_bytes(content);sha=hashlib.sha256(content).hexdigest();key='synthetic-r'+str(number)
        config={'report_id':'synthetic-lifecycle','title':'SYNTHETIC rehearsal, not a business report',
                'candidate_key':key,'candidate_cpt':'candidate.cpt','as_of':'2026-01-01',
                'questions':{'marker':question} if number==1 else {},
                'reports':[{'id':'one','title':'Synthetic fixture','preview_status':'pending',
                            'question_ids':['marker'] if number==1 else []}]}
        write(folder/'config.json',config)
        job={'config':'config.json','runtime_config':str(runtime),'output':'deployment','iteration':number,'port':1}
        if number>1:
            snapshot=archive/'Synthetic Lifecycle__synthetic-lifecycle';work=folder/'feedback'
            run('prepare_feedback_workset.py','--archive',snapshot,'--output',work,
                '--parent-sha256',last_sha,'--candidate-sha256',sha)
            ledger=json.loads((work/'resolution.json').read_text(encoding='utf8'))
            # A synthetic file marker, never a financial verification.
            _require(candidate.read_bytes()==('<Synthetic marker="'+str(number)+'"/>').encode(),'Synthetic marker mismatch')
            (work/'changed.cpt').write_bytes(content)
            write(work/'check.json',{'candidate_sha256':sha,'status':'passed',
                'scope':['SYNTHETIC ONLY: exact marker equals '+str(number)]})
            ref=lambda name:{'path':name,'sha256':hashlib.sha256((work/name).read_bytes()).hexdigest()}
            guidance=[]
            for entry in ledger['entries']:
                record=json.loads((work/entry['source']['path']).read_text(encoding='utf8'))
                payload=json.loads(record['original']['payload'])
                if payload.get('overall')!='确认完全正确':guidance.append((record['source_record_id'],entry))
            latest=max(guidance,key=lambda pair:pair[0])[1]
            for entry in ledger['entries']:
                if entry is latest:
                    entry.update(status='applied',note='Synthetic next-marker instruction implemented and asserted',
                        changes=[ref('changed.cpt')],verification=[ref('check.json')])
                elif any(entry is value for _,value in guidance):
                    entry.update(status='superseded',superseded_by=latest['feedback_ref'],
                        note='Later synthetic marker instruction supersedes previous marker')
                else:
                    entry.update(status='engineering_pending',note='Historical role approval retained only; never inherited by a new candidate')
            write(work/'resolution.json',ledger)
            job.update(parent_sha256=last_sha,feedback_resolution=str(work/'resolution.json'),feedback_archive=str(snapshot))
        with closing(socket.socket()) as available:
            available.bind(('127.0.0.1',0));job['port']=available.getsockname()[1]
        write(folder/'publish.json',job)
        published=run('publish_review.py','--job',folder/'publish.json')
        _require(published['candidate_sha256']==sha and published['human_approved'] is False,'Published identity or approval mismatch')
        deployment=folder/'deployment';log=(deployment/'private/rehearsal-server.log').open('wb')
        options={'start_new_session':True} if sys.platform.startswith('linux') else {}
        if sys.platform=='win32':options['creationflags']=subprocess.CREATE_NO_WINDOW
        try:
            server=subprocess.Popen([sys.executable,published['server'],'--config',published['runtime_config'],
                '--port',str(job['port'])],stdin=subprocess.DEVNULL,stdout=log,stderr=log,**options)
        except BaseException:
            log.close();raise
        base='http://127.0.0.1:'+str(job['port'])
        client=urllib.request.build_opener(urllib.request.ProxyHandler({}),
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        def request(path,body=None,headers=None):
            with client.open(urllib.request.Request(base+path,data=body,headers=headers or {}),timeout=4) as response:
                return response.read()
        try:
            for _ in range(80):
                if server.poll() is not None:raise RuntimeError('Synthetic HTTP server exited; inspect private log')
                try:
                    if request('/health')==b'ok':break
                except OSError:time.sleep(.1)
            else:raise RuntimeError('Synthetic server did not become ready')
            request('/login',urllib.parse.urlencode(credentials).encode())
            _require(hashlib.sha256(request('/'+key+'/candidate.cpt')).hexdigest()==sha,'Downloaded candidate mismatch')
            token=json.loads(request('/csrf'))['csrf']
            def history(role):
                query=urllib.parse.urlencode({'audience':role,'candidate_key':key,'cpt_sha256':sha,'review_kind':'whole_report'})
                return json.loads(request('/stage-reviews?'+query))['reviews']
            _require(history('finance')==[] and history('it')==[],'New candidate inherited a previous decision')
            def submit(review):
                payload={'candidate_key':key,'cpt_sha256':sha,'displayed_cpt_sha256':sha,'human_review':review}
                result=json.loads(request('/stage-review',json.dumps(payload).encode(),
                    {'Content-Type':'application/json','X-CSRF-Token':token}))
                _require(result['persisted'] and result['automatic_approval'] is False,'Missing persistence receipt or unexpected automatic approval')
                return result['id']
            if number==1:
                revision=json.loads((Path(published['site'])/'review-questions.json').read_text()) [key]['marker']
                submit({'audience':'finance','reviewer':'SYNTHETIC_REVIEWER','overall':'待确认',
                    'notes':'SYNTHETIC next marker 2','question_id':'marker','question_revision':revision})
            identities={}
            for role in ('finance','it'):
                approved=number==3 or role=='it'
                identities[role]=submit({'audience':role,'reviewer':'SYNTHETIC_REVIEWER','review_kind':'whole_report',
                    'overall':'确认完全正确' if approved else '仍有问题','reviewed_entire_cpt':approved,
                    'notes':'' if approved else 'SYNTHETIC next marker '+str(number+1)})
                _require(history(role)[0]['id']==identities[role],'Saved role decision was not read back')
            _require(identities['finance']!=identities['it'],'Role records were mixed')
            rounds.append({'iteration':number,'candidate_sha256':sha,'fresh_publish_process':True,
                           'fresh_server_pid':server.pid,'role_receipts':identities})
        finally:
            if server.poll() is None:server.terminate()
            try:server.wait(timeout=8)
            except subprocess.TimeoutExpired:server.kill();server.wait(timeout=8)
            log.close()
        write(registry,[{'report_id':'synthetic-lifecycle','report_name':'Synthetic Lifecycle',
            'source_id':'synthetic-source','database':str(database),'site':published['site']}])
        run('sync_review_archive.py','--registry',registry,'--root',archive)
        last_sha=sha
    repeated=run('sync_review_archive.py','--registry',registry,'--root',archive)
    with closing(sqlite3.connect(database)) as db:
        retained=db.execute('SELECT COUNT(*) FROM reviews').fetchone()[0]
    records=list((archive/'Synthetic Lifecycle__synthetic-lifecycle/records').glob('*.json'))
    _require(retained==7 and len(records)==7 and repeated['added']==0,'Feedback was lost or archive synchronization duplicated records')
    result={'synthetic_only':True,'rounds_verified':3,'records_retained':retained,'archive_records':len(records),
            'repeat_archive_added':repeated['added'],'fresh_processes':True,
            'new_candidate_starts_without_old_final_decisions':True,'rounds':rounds,
            'model_called':False,'business_databases_accessed':False,'production_feedback_modified':False}
    write(root/'lifecycle-verification.json',result)
    return result
