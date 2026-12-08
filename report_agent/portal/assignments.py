"""Private per-account collaboration; independent of report approval and company DBs."""
import json,time,uuid,hashlib


class Assignments:
    def __init__(self,store,accounts):
        self.store,self.accounts=store,accounts
        with store.connect() as db:
            db.executescript('''CREATE TABLE IF NOT EXISTS assignments(
              id TEXT PRIMARY KEY,task_id TEXT NOT NULL,creator TEXT NOT NULL,assignee TEXT NOT NULL,
              state TEXT NOT NULL,created REAL NOT NULL,context TEXT NOT NULL);
              CREATE TABLE IF NOT EXISTS assignment_events(
              id INTEGER PRIMARY KEY,issue_id TEXT NOT NULL,actor TEXT NOT NULL,action TEXT NOT NULL,
              text TEXT NOT NULL,created REAL NOT NULL,request_key TEXT UNIQUE NOT NULL,digest TEXT NOT NULL);''')

    def members(self):
        return [dict(username=u,name=a['reviewer'],role='IT' if a['role']=='it' else 'Finance')
                for u,a in self.accounts.items() if a.get('personal') and a['role'] in {'it','operator','finance'}]

    def inbox(self,user):
        with self.store.connect() as db:
            rows=db.execute('SELECT * FROM assignments WHERE creator=? OR assignee=? ORDER BY created DESC',(user,user)).fetchall()
            out=[]
            for row in rows:
                item=dict(row);item['context']=json.loads(item['context'])
                item['events']=[dict(r) for r in db.execute('SELECT id,actor,action,text,created FROM assignment_events WHERE issue_id=? ORDER BY id',(row['id'],))]
                out.append(item)
            return out

    def act(self,user,body,portal):
        if user not in self.accounts:raise ValueError('Unknown account')
        action=body.get('action');text=body.get('text','');key=body.get('idempotency_key')
        if action not in {'create','reply','remind','close','reopen'}:raise ValueError('Unknown collaboration action')
        if not isinstance(text,str) or len(text)>6000 or (action in {'create','reply'} and not text.strip()):raise ValueError('Question or reply required')
        if not isinstance(key,str) or not 1<=len(key)<=200:raise ValueError('Request key required')
        digest=hashlib.sha256(json.dumps(body,sort_keys=True,ensure_ascii=False).encode()).hexdigest();request_key=user+':'+key
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            old=db.execute('SELECT issue_id,digest FROM assignment_events WHERE request_key=?',(request_key,)).fetchone()
            if old:
                if old['digest']!=digest:raise ValueError('Request key reused with different content')
                return {'saved':True,'issue_id':old['issue_id']}
            if action=='create':
                if body.get('assignee') not in {m['username'] for m in self.members()}:raise ValueError('Select a registered personal member')
                task=portal.store.get(body['task_id']);candidate=portal._candidate(task)
                if body.get('candidate_sha256')!=(candidate or {}).get('sha256'):raise ValueError('Report candidate changed')
                context=body.get('context','');due=body.get('due','')
                if not isinstance(context,str) or len(context)>400 or not isinstance(due,str) or len(due)>40:raise ValueError('Invalid context')
                issue=uuid.uuid4().hex
                snapshot={'title':task['data']['title'],'revision':task['revision'],'candidate_sha256':(candidate or {}).get('sha256'),
                          'problem':context,'due':due}
                db.execute('INSERT INTO assignments VALUES(?,?,?,?,?,?,?)',(issue,task['id'],user,body['assignee'],'open',time.time(),json.dumps(snapshot,ensure_ascii=False)))
            else:
                issue=body['issue_id'];row=db.execute('SELECT * FROM assignments WHERE id=?',(issue,)).fetchone()
                if not row or user not in {row['creator'],row['assignee']}:raise ValueError('Not a participant')
                if action in {'close','reopen','remind'} and user!=row['creator']:raise ValueError('Only initiator can close, reopen or remind')
                if action in {'reply','remind'} and row['state']=='closed':raise ValueError('Issue is closed')
                if action in {'close','reopen'} or (action=='reply' and user==row['assignee']):
                    state={'reply':'replied','close':'closed','reopen':'open'}[action]
                    db.execute('UPDATE assignments SET state=? WHERE id=?',(state,issue))
            db.execute('INSERT INTO assignment_events(issue_id,actor,action,text,created,request_key,digest) VALUES(?,?,?,?,?,?,?)',
                       (issue,user,action,text,time.time(),request_key,digest))
        return {'saved':True,'issue_id':issue}

    def notifications(self,user):
        out=[]
        for item in self.inbox(user):
            for e in item['events']:
                if e['actor']==user:continue
                text={'create':'指派你核对问题','reply':'回复了核对问题','remind':'催办核对问题','close':'确认问题已解决','reopen':'重新打开了核对问题'}[e['action']]
                out.append(dict(id='assignment:'+str(e['id']),task_id=item['task_id'],kind='assignment_'+e['action'],
                    created=e['created'],message=e['actor']+' '+text,title=item['context']['title'],
                    revision='r'+str(item['context']['revision']),personal=True,synthetic=False))
        return out
