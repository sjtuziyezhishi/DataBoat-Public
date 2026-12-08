"""Immutable offline audit of pinned evaluation artifacts; no execution seam."""
import csv
import hashlib
import json
from pathlib import Path
import tempfile

from .scorecard import build_scorecard
from .field_scope_audit import audit_field_scope


def audit_score_artifacts(job_path, output):
    job_path=Path(job_path).resolve();output=Path(output).resolve()
    if output.exists():
        raise FileExistsError('Audit output already exists')
    def read(path):
        if path.stat().st_size>64*1024*1024:
            raise ValueError('Audit input exceeds byte budget')
        return path.read_bytes()
    job_raw=read(job_path);job=json.loads(job_raw.decode('utf-8-sig'))
    if not isinstance(job.get('entries'),list) or not job['entries']:
        raise ValueError('Pinned result entries required')
    entries=[];seen=set();details=[]
    def pinned(item,key):
        path=(job_path.parent/item[key+'_file']).resolve();raw=read(path)
        sha=hashlib.sha256(raw).hexdigest()
        if sha!=item.get(key+'_sha256'):
            raise ValueError('Pinned audit input changed: '+key)
        return json.loads(raw.decode('utf-8-sig')),sha
    for item in job['entries']:
        identity=(item.get('case_id'),item.get('round'))
        if any(not isinstance(v,str) or not v for v in identity) or identity in seen:
            raise ValueError('Unique case/round identity required')
        seen.add(identity)
        result,sha=pinned(item,'result');card=build_scorecard(result)
        scope=None;scope_sha=None
        if 'scope_file' in item:
            declaration,scope_sha=pinned(item,'scope')
            scope=audit_field_scope(**declaration)
        record={'case_id':identity[0],'round':identity[1],'result_sha256':sha,
            'execution_state':result.get('state'),'strict_score_preserved':result.get('field_accuracy'),
            'primary_metric':'value_overlap_accuracy','primary_score_version':'proportional-values-v1',
            'primary_score':card['value_overlap_accuracy'],
            'source_primary_metric':result.get('primary_metric'),
            'source_primary_score':result.get('primary_score'),
            'scorecard':card,'field_scope_audit':scope,'scope_sha256':scope_sha,
            'scope_audited':scope is not None,'generation_state':item.get('generation_state','unknown'),
            'full_required_scope_accuracy':card['strict_field_accuracy'] if scope and scope['scope_complete'] else None,
            'scope_counts_are_separate_from_measured_value_counts':True,
            'views':[]}
        for view in (result.get('field_metrics') or {}).get('views',[]):
            record['views'].append({k:view.get(k) for k in
                ['id','reference_rows','candidate_rows','comparison_scope','reason']})
            for field in view.get('fields',[]):
                details.append({'case_id':identity[0],'round':identity[1],'dataset':view['id'],
                    'field':field['name'],'strict_state':field.get('state'),
                    'matched_values':field.get('matched_cells'),'compared_values':field.get('expected_cells'),
                    'partial_value_accuracy':field.get('value_accuracy'),
                    'association_scope':view.get('comparison_scope')})
        entries.append(record)
    report={'version':'offline-score-audit-v2','primary_metric':'value_overlap_accuracy',
        'primary_score_version':'proportional-values-v1','job_sha256':hashlib.sha256(job_raw).hexdigest(),
        'model_calls':0,'database_calls':0,'old_artifacts_modified':False,'entries':entries,
        'no_forced_nonzero_scores':True,'business_validated':False}
    lines=['# Benchmark score audit','',
        'Offline replay of frozen result files. No new generation or database calls. Partial unkeyed overlap is not record correctness.',
        '', '|Round|Case|Strict field % (old scope)|Partial value %|Keyed cell %|Scored / required fields|Scope complete|',
        '|---|---|---:|---:|---:|---:|---|']
    def fmt(value):return 'unknown' if value is None else f'{value:.2f}'
    for r in entries:
        c=r['scorecard']
        scope=r['field_scope_audit']
        counts=f"{scope['scored_field_count']} / {scope['required_field_count']}" if scope else 'unknown'
        complete=scope['scope_complete'] if scope else 'unknown'
        lines.append(f"|{r['round']}|{r['case_id']}|{fmt(c['strict_field_accuracy'])}|{fmt(c['value_overlap_accuracy'])}|{fmt(c['keyed_cell_accuracy'])}|{counts}|{complete}|")
    output.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.score-audit-',dir=output.parent) as temp:
        stage=Path(temp)/'audit';stage.mkdir()
        (stage/'report.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
        (stage/'report.md').write_text('\n'.join(lines)+'\n',encoding='utf-8')
        with (stage/'fields.csv').open('w',encoding='utf-8-sig',newline='') as f:
            writer=csv.DictWriter(f,fieldnames=['case_id','round','dataset','field','strict_state',
                'matched_values','compared_values','partial_value_accuracy','association_scope'])
            writer.writeheader();writer.writerows(details)
        (stage/'job.json').write_bytes(job_raw)
        if output.exists():raise FileExistsError('Audit output appeared during replay')
        stage.rename(output)
    return report
