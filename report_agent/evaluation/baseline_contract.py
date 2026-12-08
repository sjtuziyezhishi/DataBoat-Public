"""Detect weakened baselines by comparing frozen control inputs and policies."""
import hashlib
import json
from pathlib import Path


def audit_baseline_preservation(control_job, baseline_job):
    control_job=Path(control_job).resolve();baseline_job=Path(baseline_job).resolve()
    control=json.loads(control_job.read_text(encoding='utf-8-sig'))
    baseline=json.loads(baseline_job.read_text(encoding='utf-8-sig'))
    file_keys={'source_cpt','evidence_index','requirements_file','source_contracts_file','human_guides_file'}
    violations=[];pins={}
    def pin(job,config,key):
        if not config.get(key):return None,None
        path=(job.parent/config[key]).resolve();raw=path.read_bytes()
        return hashlib.sha256(raw).hexdigest(),raw
    counts=[]
    for key in sorted(file_keys):
        a,araw=pin(control_job,control,key);b,braw=pin(baseline_job,baseline,key)
        pins[key]={'control_sha256':a,'baseline_sha256':b}
        if a!=b:
            violations.append('existing_guidance_changed' if key=='human_guides_file' else key+'_changed')
        if key=='human_guides_file':
            for raw in [araw,braw]:
                guides=json.loads(raw.decode('utf-8-sig')) if raw else []
                if not isinstance(guides,list):raise ValueError('Guidance list required')
                counts.append(len(guides))
    ignored=file_keys|{'output'}
    for key in sorted((control.keys()|baseline.keys())-ignored):
        if control.get(key)!=baseline.get(key):
            violations.append('evidence_feedback_policy_changed' if key=='evidence_feedback' else key+'_changed')
    return {'audit_version':'baseline-preservation-v1','preserved':not violations,
        'violations':violations,'input_fingerprints':pins,
        'control_guide_count':counts[0],'baseline_guide_count':counts[1],
        'control_job_sha256':hashlib.sha256(control_job.read_bytes()).hexdigest(),
        'baseline_job_sha256':hashlib.sha256(baseline_job.read_bytes()).hexdigest(),
        'model_calls':0,'database_calls':0,'business_validated':False}
