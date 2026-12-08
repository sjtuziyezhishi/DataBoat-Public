"""Private semantic repository ingestion/export; never approves legacy guidance."""
import hashlib,json,sqlite3,tempfile
from pathlib import Path
from report_agent.requirements.confirmation import _sha,_json,_text

def capture_guidance(store,source,*,report_id,source_sha256,origin):
    _text(report_id,'report_id')
    if origin not in {'legacy_source_guidance','manager_guidance','simulated_feedback','enterprise_review'}:
        raise ValueError('Explicit guidance origin required')
    source=Path(source)
    if source.stat().st_size>32*1024*1024:raise ValueError('Guidance byte budget exceeded')
    raw=source.read_bytes()
    if hashlib.sha256(raw).hexdigest()!=source_sha256:raise ValueError('Guidance fingerprint changed')
    rows=json.loads(raw.decode('utf-8-sig'))
    if not isinstance(rows,list) or len(rows)>1000:raise ValueError('Bounded guidance list required')
    records=[]
    for row in rows:
        if not isinstance(row,dict) or row.get('report_id')!=report_id:raise ValueError('Guidance report mismatch')
        for key in ('id','instruction'):_text(row.get(key),key)
        for key in ('roles','source_refs'):
            if not isinstance(row.get(key),list) or not row[key] or any(not isinstance(v,str) or not v for v in row[key]):
                raise ValueError('Guidance roles and source references required')
        value={'format':'databoat.guidance.observation.v1','report_id':report_id,
            'source_sha256':source_sha256,'guide_id':row['id'],'origin':origin,'original_record':row,
            'status':'observed','automatic_approval':False}
        value['sha256']=_sha(value);records.append(value)
    with sqlite3.connect(store.path) as db:
        db.execute('CREATE TABLE IF NOT EXISTS knowledge_observations (sha256 TEXT PRIMARY KEY, record TEXT NOT NULL)')
        for record in records:db.execute('INSERT OR IGNORE INTO knowledge_observations VALUES (?,?)',(record['sha256'],_json(record)))
    return records

def export_repository(store,output):
    output=Path(output).resolve()
    if output.exists():raise FileExistsError(output)
    with sqlite3.connect(store.path) as db:
        db.execute('BEGIN')
        versions=[json.loads(r[0]) for r in db.execute('SELECT record FROM confirmed_knowledge ORDER BY entry_id,version')]
        tables={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        observations=[json.loads(r[0]) for r in db.execute('SELECT record FROM knowledge_observations ORDER BY sha256')] if 'knowledge_observations' in tables else []
        uses=[json.loads(r[0]) for r in db.execute('SELECT record FROM knowledge_uses ORDER BY sha256')]
    for row in versions:
        if row['sha256']!=_sha({k:v for k,v in row.items() if k not in {'sha256','created_at'}}):raise ValueError('Knowledge version tampered')
    for row in observations+uses:
        if row['sha256']!=_sha({k:v for k,v in row.items() if k!='sha256'}):raise ValueError('Observation/use receipt tampered')
    latest={r['entry_id']:r for r in versions}
    from datetime import date
    when=date.today()
    superseded=set()
    for replacement in latest.values():
        target=latest.get(replacement.get('supersedes',''))
        if not target or replacement['status']!='approved' or target['status']!='approved':continue
        keys=('term','kind','source_id','organization','schema_sha256')
        if any(replacement.get(k)!=target.get(k) for k in keys) or set(replacement['scope'])!=set(target['scope']):continue
        if date.fromisoformat(replacement['valid_from'])>when or (replacement.get('valid_until') and when>date.fromisoformat(replacement['valid_until'])):continue
        superseded.add(target['entry_id'])
    active=[r for k,r in latest.items() if r['status']=='approved' and k not in superseded]
    snapshot={'format':'databoat.semantic.repository.v1','entry_versions':versions,'observations':observations,
        'use_receipts':uses,'scope':'private archive, not automatic business approval'}
    receipt={'entry_version_count':len(versions),'observation_count':len(observations),
        'approved_entry_count':len(active),'use_receipt_count':len(uses),
        'enterprise_database_accessed':False,'repository_sha256':_sha(snapshot)}
    lines=['# Private semantic repository','',
        '原始指导/反馈、不可变规则版本与使用回执。观察不等于已批准知识；approved也不等于整份企业报表验收。',
        '',json.dumps(receipt,ensure_ascii=False,indent=2),'','## Rule versions']
    for r in versions:
        lines+=['',f"### {r['entry_id']} v{r['version']} — {r['status']}",
                json.dumps(r,ensure_ascii=False,indent=2)]
    lines+=['','## Observations (not automatically reusable)']
    for r in observations:lines+=['',json.dumps(r,ensure_ascii=False,indent=2)]
    output.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.semantic-export-',dir=output.parent) as temp:
        stage=Path(temp)/'snapshot';stage.mkdir(mode=0o700)
        for name,value in [('repository.json',snapshot),('receipt.json',receipt)]:
            target=stage/name;target.write_text(json.dumps(value,ensure_ascii=False,indent=2),encoding='utf8');target.chmod(0o600)
        (stage/'README.md').write_text('\n'.join(lines)+'\n',encoding='utf8');(stage/'README.md').chmod(0o600)
        if output.exists():raise FileExistsError(output)
        stage.rename(output)
    return receipt
