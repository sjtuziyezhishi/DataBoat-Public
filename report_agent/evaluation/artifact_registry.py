"""Permit fresh candidates without unlocking immutable reference artifacts.

The administrator-owned adapter callback must perform the existing physical SQL
gate and derive types from its frozen catalog. No callback comes from a model.
Registration here is not SQL execution or business correctness certification.
"""
import hashlib
import copy


def resolve_artifact_spec(raw, request, config, validated_candidate_contract):
    if len(raw)>16*1024*1024: raise ValueError('CPT exceeds byte budget')
    digest=hashlib.sha256(raw).hexdigest()
    if digest!=request['cpt_sha256']: raise ValueError('CPT fingerprint mismatch')
    existing=config.get('artifacts',{}).get(digest)
    if existing is not None: return copy.deepcopy(existing)
    if config.get('allow_generated_candidates') is not True or request.get('artifact_role')!='candidate':
        raise ValueError('Unregistered reference or candidate not enabled')
    parameters=request['context']['parameters']
    if not isinstance(parameters,dict): raise ValueError('Explicit parameters required')
    spec=validated_candidate_contract(raw,request)
    if not isinstance(spec,dict) or spec.get('original_alias') not in config.get('candidate_aliases',[]):
        raise ValueError('New candidate target alias not registered')
    columns=spec.get('columns')
    if not isinstance(columns,list) or not columns:
        raise ValueError('Independently derived output types required')
    names=[c['name'] for c in columns]
    if any(not isinstance(n,str) or not n for n in names) or len(set(names))!=len(names):
        raise ValueError('Invalid output contract')
    return {**copy.deepcopy(spec),'parameters':copy.deepcopy(parameters),
            'registration':'new_candidate_from_validated_catalog','artifact_sha256':digest}
