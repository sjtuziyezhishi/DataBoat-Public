"""Rebuild saved SQL/CPT artifacts offline; never replay business queries."""
import hashlib
import json
from pathlib import Path, PurePosixPath
import xml.etree.ElementTree as ET
from .original_migration import build_original_migration
from report_agent.review.iteration import prepare_iteration
from report_agent.review.site import _file, _slug


def export_case(source_path, candidate_path, report_id, output, *, review_config=None, model_settings=None):
    """Freeze existing artifacts, not claims that a historical review was valid."""
    _slug(report_id)
    output=Path(output).resolve()
    if output.exists():raise ValueError('Export destination already exists')
    source=Path(source_path).read_bytes();candidate=Path(candidate_path).read_bytes()
    rows=[];queries={};connections={}
    for index,node in enumerate(ET.fromstring(candidate).findall('./TableDataMap/TableData'),1):
        if node.find('Query') is None:continue
        name=node.get('name');queries[name]=node.findtext('Query','');connections[name]=node.findtext('Connection/DatabaseName','')
        rows.append({'name':name,'sql_file':f'sql/{index:03}.sql','connection':connections[name]})
    if build_original_migration(source,queries,connections)!=candidate:
        raise ValueError('Saved candidate cannot be reproduced from this original template; preserve its actual template lineage')
    config=None;snapshots={}
    if review_config:
        path=Path(review_config).resolve();config=json.loads(path.read_text(encoding='utf-8-sig'))
        if 'feedback_implementation' in config:
            raise ValueError('Cannot export a follow-up configuration as a first review')
        provenance_path=path.parent.parent/'iteration.json'
        if not provenance_path.is_file():raise ValueError('First review export requires its original iteration receipt')
        provenance=json.loads(provenance_path.read_text(encoding='utf-8-sig'))
        _first_review_provenance(provenance,path.read_bytes(),hashlib.sha256(candidate).hexdigest())
        if _file(path.parent,config['candidate_cpt'],{'.cpt'}).read_bytes()!=candidate:
            raise ValueError('Review configuration points to a different candidate')
        names=[config['candidate_cpt']]+[r['screenshot'] for r in config['reports'] if r.get('screenshot')]+[r['path'] for r in config.get('attachments',[])]
        for name in names:snapshots['review-input/'+name]=_file(path.parent,name,{'.cpt','.png','.jpg','.jpeg','.webp','.zip','.txt','.md','.pdf'}).read_bytes()
        snapshots['review-input/config.json']=path.read_bytes()
        snapshots['review-input/original-iteration.json']=provenance_path.read_bytes()
    snapshots['source.cpt']=source
    for row in rows:snapshots[row['sql_file']]=queries[row['name']].encode('utf8')
    output.mkdir(parents=True)
    for name,raw in snapshots.items():
        target=_relative(output,name);target.parent.mkdir(parents=True,exist_ok=True);target.write_bytes(raw)
    manifest={'report_id':report_id,'inputs':{n:hashlib.sha256(raw).hexdigest() for n,raw in snapshots.items()},
              'migration':{'source_cpt':'source.cpt','source_sha256':hashlib.sha256(source).hexdigest(),'datasets':rows},
              'expected_candidate_sha256':hashlib.sha256(candidate).hexdigest()}
    if config:manifest['review']={'config':'review-input/config.json','iteration':1,'provenance':'review-input/original-iteration.json'}
    if model_settings:manifest['model_settings']=dict(model_settings)
    path=output/'case.json';path.write_text(json.dumps(manifest,ensure_ascii=False,indent=2),encoding='utf8')
    return path


def _relative(root, name):
    if not isinstance(name,str) or not name or '\\' in name or ':' in name or PurePosixPath(name).is_absolute() or '..' in PurePosixPath(name).parts:
        raise ValueError('Case input path must be relative and stay inside the case')
    target=(root/name).resolve()
    if not target.is_relative_to(root):raise ValueError('Case input path escapes its root')
    return target


def _first_review_provenance(receipt, config_bytes, candidate_sha):
    if receipt.get('iteration')!=1 or receipt.get('parent_cpt_sha256') or receipt.get('feedback_refs'):
        raise ValueError('Cannot downgrade a follow-up review to a first review')
    if receipt.get('candidate_sha256')!=candidate_sha or receipt.get('input_files',{}).get('config.json')!=hashlib.sha256(config_bytes).hexdigest():
        raise ValueError('Original first review receipt does not match frozen inputs')


def rebuild_case(manifest_path, output):
    manifest_path=Path(manifest_path).resolve();output=Path(output).resolve()
    if output.exists():raise ValueError('Refusing to overwrite an existing case')
    manifest=json.loads(manifest_path.read_text(encoding='utf-8-sig'))
    snapshots={}
    for name,digest in manifest['inputs'].items():
        source=_relative(manifest_path.parent,name)
        if source.stat().st_size>64*1024*1024:raise ValueError('Case input exceeds file budget')
        raw=source.read_bytes()
        if hashlib.sha256(raw).hexdigest()!=digest:raise ValueError('Case input fingerprint changed: '+name)
        snapshots[name]=raw
    migration=manifest['migration'];source=snapshots[migration['source_cpt']]
    if hashlib.sha256(source).hexdigest()!=migration['source_sha256']:raise ValueError('Source fingerprint changed')
    rows=migration['datasets'];names=[r['name'] for r in rows]
    if len(names)!=len(set(names)):raise ValueError('Duplicate dataset in case')
    # Match text-file reads on every OS; Windows snapshots often contain CRLF.
    candidate=build_original_migration(source,{r['name']:snapshots[r['sql_file']].decode('utf-8-sig').replace('\r\n','\n').replace('\r','\n') for r in rows},
                                       {r['name']:r['connection'] for r in rows})
    sha=hashlib.sha256(candidate).hexdigest()
    if manifest.get('expected_candidate_sha256',sha)!=sha:raise ValueError('Rebuilt candidate fingerprint does not match expected candidate')
    review=manifest.get('review')
    if review and review['iteration']==1:
        config_raw=snapshots[review['config']]
        if 'feedback_implementation' in json.loads(config_raw.decode('utf-8-sig')):
            raise ValueError('Cannot restore follow-up claims under a first review')
        if not review.get('provenance'):raise ValueError('First review reconstruction requires original provenance')
        _first_review_provenance(json.loads(snapshots[review['provenance']].decode('utf-8-sig')),config_raw,sha)
    output.mkdir(parents=True)
    inputs=output/'inputs';inputs.mkdir()
    for name,raw in snapshots.items():
        dest=_relative(inputs,name);dest.parent.mkdir(parents=True,exist_ok=True);dest.write_bytes(raw)
    (output/'case-manifest.json').write_text(json.dumps(manifest,ensure_ascii=False,indent=2),encoding='utf8')
    (output/'candidate.cpt').write_bytes(candidate)
    receipt={'report_id':manifest['report_id'],'candidate_sha256':sha,'database_accessed':False,'model_called':False,
             'historical_screenshots_are_not_live':True,'business_validation':'not_repeated','human_approved':False}
    if review:
        config_path=_relative(inputs,review['config']);config=json.loads(config_path.read_text(encoding='utf-8-sig'))
        target=_relative(config_path.parent,config['candidate_cpt'])
        if target.exists():
            if target.read_bytes()!=candidate:raise ValueError('Review candidate differs from rebuilt candidate')
        else:target.write_bytes(candidate)
        resolution=_relative(inputs,review['feedback_resolution']) if review.get('feedback_resolution') else None
        archive=_relative(inputs,review['feedback_archive']) if review.get('feedback_archive') else None
        receipt['review']=prepare_iteration(config_path,output/'review',review['iteration'],parent_sha256=review.get('parent_sha256'),
             feedback_refs=review.get('feedback_refs',[]),model_settings=manifest.get('model_settings'),feedback_resolution=resolution,feedback_archive=archive)
    (output/'rebuild-receipt.json').write_text(json.dumps(receipt,ensure_ascii=False,indent=2),encoding='utf8')
    return receipt
