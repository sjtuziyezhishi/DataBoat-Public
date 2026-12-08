"""Strict JSON contracts and stable artifact content fingerprints."""
from copy import deepcopy
from datetime import date
from decimal import Decimal, InvalidOperation
import hashlib
import json


def artifact_hash(value: dict) -> str:
    if not isinstance(value, dict):
        raise ValueError('artifact must be an object')
    payload = {key: item for key, item in value.items() if key not in {'sha256', 'created_at', 'updated_at'}}
    try:
        raw = json.dumps(payload, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise ValueError('artifact must contain finite JSON values') from exc
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()


def _object(value, allowed, required=()):
    if not isinstance(value, dict) or set(value) - set(allowed) or set(required) - set(value):
        raise ValueError('invalid contract object fields')


def _text(value, name):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(name + ' must be non-empty text')


def _list(value, name):
    if not isinstance(value, list):
        raise ValueError(name + ' must be a list')


def load_requirement(value: dict) -> dict:
    required = {'schema_version','report_id','revision_id','grain','fields','scope','parameters','metrics'}
    _object(value, required | {'parent_revision_id','sha256','created_at','updated_at','title','sorting','unknowns','guidance'}, required)
    if type(value['schema_version']) is not int or value['schema_version'] != 1:
        raise ValueError('unsupported requirement version')
    for name in ('report_id','revision_id','grain'):
        _text(value[name], name)
    if 'title' in value:
        _text(value['title'], 'title')
    if value.get('parent_revision_id') is not None:
        _text(value['parent_revision_id'], 'parent_revision_id')
    _list(value['fields'], 'fields')
    if not value['fields']:
        raise ValueError('fields must not be empty')
    ids = set()
    for item in value['fields']:
        _object(item, {'id','label','meaning'}, {'id','label','meaning'})
        for name in ('id','label','meaning'): _text(item[name], name)
        if item['id'] in ids: raise ValueError('duplicate field ID')
        ids.add(item['id'])
    if not isinstance(value['scope'], dict): raise ValueError('scope must be an object')
    if set(value['scope']) - {'organization','currency','date','status','start_date','end_date','as_of_date'}:
        raise ValueError('unsupported scope key')
    for name, item in value['scope'].items():
        _text(name, 'scope name')
        _object(item, {'state','value'}, {'state','value'})
        if item['state'] not in {'unknown','confirmed'}: raise ValueError('invalid scope state')
        if (item['state']=='unknown') != (item['value'] is None): raise ValueError('scope state conflicts with value')
        if item['value'] is not None and not isinstance(item['value'], (str,int,float,bool,list)):
            raise ValueError('invalid scope value')
        if isinstance(item['value'], list) and any(type(part) not in (str,int,float,bool) for part in item['value']):
            raise ValueError('scope lists must contain scalar values')
    _list(value['parameters'], 'parameters')
    names = set()
    for item in value['parameters']:
        _object(item, {'name','type','default'}, {'name','type'})
        _text(item['name'], 'parameter name')
        if item['name'] in names: raise ValueError('duplicate parameter name')
        names.add(item['name'])
        kind = item['type']
        if kind not in {'text','integer','decimal','date','boolean'}: raise ValueError('unknown parameter type')
        default = item.get('default')
        if default is None: continue
        valid = {'text': isinstance(default,str), 'integer': type(default) is int,
                 'boolean': type(default) is bool, 'date': isinstance(default,str),
                 'decimal': type(default) in (int,float,str)}[kind]
        if not valid: raise ValueError('invalid parameter default type')
        try:
            if kind=='date': date.fromisoformat(default)
            if kind=='decimal' and not Decimal(str(default)).is_finite(): raise ValueError('nonfinite decimal')
        except (ValueError, InvalidOperation) as exc: raise ValueError('invalid parameter default') from exc
    _list(value['metrics'], 'metrics')
    metric_ids=set()
    for item in value['metrics']:
        _object(item, {'id','label','meaning','formula','unit','field_ids'}, {'id','formula'})
        _text(item['id'], 'metric ID'); _text(item['formula'], 'formula')
        for name in ('label','meaning','unit'):
            if name in item: _text(item[name], name)
        if item['id'] in metric_ids: raise ValueError('duplicate metric ID')
        metric_ids.add(item['id'])
        if 'field_ids' in item:
            _list(item['field_ids'], 'field_ids')
            if any(field not in ids for field in item['field_ids']): raise ValueError('unknown metric field')
    for name in ('sorting','unknowns','guidance'):
        if name in value:
            _list(value[name], name)
            if any(not isinstance(item,str) for item in value[name]): raise ValueError('invalid '+name)
    fingerprint=artifact_hash(value)
    if 'sha256' in value and value['sha256'] != fingerprint: raise ValueError('requirement fingerprint mismatch')
    return deepcopy(value)
