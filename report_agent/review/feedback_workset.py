"""Snapshot all archived feedback before interpreting it as scoped requirements."""
import hashlib
import json
import re
from pathlib import Path
from .feedback_resolution import validate_source


def prepare_workset(archive, output, parent_sha256, candidate_sha256):
    archive=Path(archive).resolve();output=Path(output).resolve()
    if output.exists():raise ValueError('Feedback workset already exists; never overwrite answers')
    if any(not re.fullmatch('[a-f0-9]{64}',v) for v in (parent_sha256,candidate_sha256)):
        raise ValueError('Parent and candidate SHA256 required')
    identity=json.loads((archive/'report.json').read_text(encoding='utf8'))
    records=[];entries=[];excluded=[]
    for path in sorted((archive/'records').glob('*.json')):
        raw=path.read_bytes();record=json.loads(raw)
        if record['report_id']!=identity['report_id']:raise ValueError('Mixed reports in archive')
        canonical=json.dumps(record['original'],ensure_ascii=False,sort_keys=True,indent=2).encode('utf8')
        if record.get('original_sha256')!=hashlib.sha256(canonical).hexdigest():raise ValueError('Archived answer fingerprint changed')
        ref=f"{record['source_id']}:{record['table']}:{record['source_record_id']}"
        payload=json.loads(record['original'].get('payload','{}'))
        records.append((path.name,raw))
        if str(payload.get('reviewer','')).startswith('SYSTEM_TEST'):
            excluded.append(ref);continue
        # The portal persists per-question answers in notes; legacy imports used answer/note.
        texts=[payload.get('notes',''),payload.get('answer',''),payload.get('note','')]
        texts.extend(str(a.get('title',''))+'：'+str(a['note']) for a in payload.get('answers',[]) if a.get('note'))
        instruction='\n'.join(t for t in texts if isinstance(t,str) and t.strip()) or '原记录无明确修改文字；需结合题目上下文判读，不构成批准。'
        entries.append({'feedback_ref':ref,'source':{'path':'sources/'+path.name,'sha256':hashlib.sha256(raw).hexdigest()},
                        'instruction':instruction,'instruction_confirmed':False,'status':'engineering_pending',
                        'note':'项目组尚未落实；不是要求审核人员重新回答。','changes':[],'verification':[],'question_ids':[]})
    output.mkdir(parents=True);(output/'sources').mkdir()
    for name,raw in records:(output/'sources'/name).write_bytes(raw)
    inventory={'report_id':identity['report_id'],'business_refs':[e['feedback_ref'] for e in entries],'excluded_system_tests':excluded}
    raw=json.dumps(inventory,ensure_ascii=False,indent=2).encode('utf8');(output/'inventory.json').write_bytes(raw)
    ledger={'report_id':identity['report_id'],'parent_sha256':parent_sha256,'candidate_sha256':candidate_sha256,
            'inventory':{'path':'inventory.json','sha256':hashlib.sha256(raw).hexdigest()},'entries':entries}
    (output/'resolution.json').write_text(json.dumps(ledger,ensure_ascii=False,indent=2),encoding='utf8')
    # Keep every business observation visible for later semantic extraction.
    # This export is private context, not a validated reusable rule or approval.
    candidates={'format':'databoat.knowledge-candidates.v1','report_id':identity['report_id'],
        'candidate_sha256':candidate_sha256,'automatic_approval':False,
        'entries':[{**e,'knowledge_status':'observed'} for e in entries]}
    (output/'knowledge-candidates.json').write_text(json.dumps(candidates,ensure_ascii=False,indent=2),encoding='utf8')
    return {'business_records':len(entries),'excluded_system_tests':len(excluded),'automatic_approval':False}


def load_guides(path):
    path=Path(path).resolve();ledger=json.loads(path.read_text(encoding='utf-8-sig'));guides=[]
    for entry in ledger['entries']:
        validate_source(path.parent,entry['source'],ledger['report_id'],entry['feedback_ref'])
        if entry.get('instruction_confirmed') is not True or entry['status'] not in {'applied','engineering_pending'}:continue
        if not str(entry.get('instruction','')).strip():raise ValueError('Confirmed guidance requires an instruction')
        guides.append({'id':entry['feedback_ref'],'report_id':ledger['report_id'],
                       'roles':['data_expert','planner','worker','monolithic','requirement'],
                       'instruction':entry['instruction'],'source_refs':[entry['feedback_ref']],
                       'source_record_sha256':entry['source']['sha256'],'status':'human_guidance',
                       'resolution_status':entry['status'],'human_approved':False})
    return guides
