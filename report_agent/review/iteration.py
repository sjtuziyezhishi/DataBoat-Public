"""Prepare one reproducible follow-up review package; no round dashboard or DB edits."""
import hashlib
import json
from pathlib import Path
import re
import shutil
from .site import build_review_site, _file
from .release import package_review_release
from .feedback_resolution import validate_resolution, implementation_report, resolution_summary

def prepare_iteration(config_path, output, iteration, *, parent_sha256=None, feedback_refs=(), model_settings=None, feedback_resolution=None, feedback_archive=None):
    config_path=Path(config_path).resolve();output=Path(output).resolve()
    if output.exists():raise ValueError('Use a new private release directory; existing files are never overwritten')
    if type(iteration) is not int or iteration<1:raise ValueError('Iteration must be a positive integer')
    refs=list(feedback_refs)
    if any(not isinstance(ref,str) or not ref.strip() for ref in refs):raise ValueError('Feedback references must be nonempty text')
    if iteration>1 and (not isinstance(parent_sha256,str) or not re.fullmatch('[a-f0-9]{64}',parent_sha256) or not refs):
        raise ValueError('Follow-up review requires parent CPT SHA256 and original feedback references')
    settings=dict(model_settings or {'status':'not_recorded'})
    allowed={'model','reasoning_effort','architecture','codex_version','timeout_seconds','retry_budget','source_commit','status','notes'}
    if set(settings)-allowed:raise ValueError('Model settings must contain metadata only, never login or API credentials')
    config=json.loads(config_path.read_text(encoding='utf-8-sig'))
    resolution=None
    snapshots={}
    if iteration>1:
        if feedback_resolution is None:raise ValueError('Follow-up review requires a feedback resolution file')
        if feedback_archive is None:raise ValueError('Follow-up review requires an independent feedback archive')
        scoped_config={**config,'_input_root':str(config_path.parent)}
        resolution,snapshots=validate_resolution(feedback_resolution,scoped_config,parent_sha256,refs,feedback_archive)
    names=[config['candidate_cpt']]+[r['screenshot'] for r in config['reports'] if r.get('screenshot')]+[a['path'] for a in config.get('attachments',[])]
    sources={name:_file(config_path.parent,name,{'.cpt','.png','.jpg','.jpeg','.webp','.zip','.txt','.md','.pdf'}) for name in names}
    output.mkdir(parents=True)
    inputs=output/'inputs';inputs.mkdir()
    for name,source in sources.items():
        target=inputs/name;target.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(source,target)
    if resolution:
        report_name='feedback-implementation.md'
        if report_name in sources:raise ValueError('Reserved implementation report filename')
        (inputs/report_name).write_text(implementation_report(resolution),encoding='utf8')
        config.setdefault('attachments',[]).append({'label':'一审意见如何落实／项目组尚未完成事项','path':report_name})
        config['feedback_implementation']=[{k:e[k] for k in ('feedback_ref','instruction','status','note')} for e in resolution['entries']]
        for name,content in snapshots.items():
            target=output/'feedback'/name;target.parent.mkdir(parents=True,exist_ok=True);target.write_bytes(content)
    (inputs/'config.json').write_text(json.dumps(config,ensure_ascii=False,indent=2),encoding='utf8')
    # Build from the exact frozen configuration and bytes, never reread live inputs.
    build=build_review_site(inputs/'config.json',output/'site')
    if resolution and build['candidate_sha256']!=resolution['candidate_sha256']:
        raise ValueError('Candidate changed after feedback verification; no release may be published')
    if hashlib.sha256((inputs/config['candidate_cpt']).read_bytes()).hexdigest()!=build['candidate_sha256']:
        raise ValueError('Frozen candidate changed during preparation; retry in a new private directory')
    receipt={'format':'evoquery.review-iteration.v1','iteration':iteration,
             'candidate_key':build['candidate_key'],'candidate_sha256':build['candidate_sha256'],
             'parent_cpt_sha256':parent_sha256,'feedback_refs':refs,'model_settings':settings,
             'human_approved':False,'old_feedback_modified':False,'automatic_deployment':False,
             'feedback_resolution':resolution_summary(resolution) if resolution else None,
             'feedback_files':{name:hashlib.sha256(raw).hexdigest() for name,raw in snapshots.items()},
             'input_files':{p.relative_to(inputs).as_posix():hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(inputs.rglob('*')) if p.is_file()}}
    package_review_release(output/'site',output/'review-site.tar.gz')
    receipt['release_sha256']=hashlib.sha256((output/'review-site.tar.gz').read_bytes()).hexdigest()
    (output/'iteration.json').write_text(json.dumps(receipt,ensure_ascii=False,indent=2),encoding='utf8')
    return receipt
