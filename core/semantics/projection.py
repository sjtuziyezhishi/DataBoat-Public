"""One bounded business-content view; private approval/evidence stays in storage."""
import re

from .validation import bounded_json, fingerprint, nonempty_text, sha256_text


# The first nine keys are the historical HTML rule vocabulary. Nested business
# definitions use the same closed vocabulary rather than copying arbitrary JSON.
_CONTENT = frozenset({'table','column','expression','formula','predicate','join',
    'statement','meaning','rule','semantic_version','concept_id','aliases','domain',
    'definition','unit','grain','time_basis','conditions','null_policy',
    'description','name','label','text','entity','field','fields','operator','value',
    'values','type','code','codes','when','then','else','and','or','not',
    'numerator','denominator','precision','scale','currency','aggregation',
    'business_confirmation','physical_validation','state','status','reason',
    'required','missing','mapping','columns','tables','left','right','keys',
    'source_field','target_field','relationship','cardinality','direction',
    'date_field','timezone','calendar','start','end','inclusive','exclusive'})
# Absolute Windows/UNC paths can follow prose or punctuation directly. POSIX
# detection is limited to known private roots, leaving units and 1/6/12 intact.
_PRIVATE_PATH = re.compile(
    r'(?<![A-Za-z0-9_])[A-Za-z]:[\\/]|\\\\[^\s\\/]+[\\/]'
    r'|(?<![A-Za-z0-9_/])/(?:root|home|private|tmp|data|mnt|srv|var|opt|workspace|workspaces|Users|etc|run)(?=/|$|[\s"\'()（）“”‘’\]])',
    re.IGNORECASE)


def project_content(content):
    """Keep confirmed business JSON only; never trim a rule to meet a budget."""
    if not isinstance(content,dict) or not content:
        raise ValueError('Nonempty semantic content required')
    content=bounded_json(content)

    def visible(value):
        if isinstance(value,dict):
            return {key:visible(child) for key,child in value.items() if key in _CONTENT}
        if isinstance(value,list):
            return [visible(child) for child in value]
        if isinstance(value,str) and _PRIVATE_PATH.search(value):
            raise ValueError('Private filesystem path cannot enter semantic projection')
        return value

    result=bounded_json(visible(content))
    if not result:
        raise ValueError('No supported business content in semantic projection')
    return result


def _check_public_values(value):
    if isinstance(value,dict):
        for item in value.values():_check_public_values(item)
    elif isinstance(value,list):
        for item in value:_check_public_values(item)
    elif isinstance(value,str) and _PRIVATE_PATH.search(value):
        raise ValueError('Private filesystem path cannot enter semantic projection')


def project_entry(entry):
    """Project a fingerprint-verified approved version, retaining its identity."""
    if (entry.get('status')!='approved' or entry.get('sha256')!=fingerprint(
            {k:v for k,v in entry.items() if k not in {'sha256','created_at'}})):
        raise ValueError('Only fingerprinted approved knowledge may enter model input')
    value={key:entry[key] for key in ('entry_id','version','sha256','term','kind','scope')}
    for key in ('entry_id','term','kind'):
        nonempty_text(value[key],key)
    sha256_text(value['sha256'])
    if type(value['version']) is not int or value['version']<1:
        raise ValueError('Positive semantic version required')
    value['content']=project_content(entry['content'])
    for key in ('aliases','concept_id','semantic_version','domain'):
        if key in entry:value[key]=project_content({key:entry[key]})[key]
    if 'technical_binding' in entry:
        # Business approval never supplies a physical identifier or source gate.
        binding=entry['technical_binding']
        if not isinstance(binding,dict):
            raise ValueError('Explicit technical binding state required')
        if binding.get('status') in {'pending','not_required'}:
            value['technical_binding']={'status':binding['status']}
        elif binding.get('state') in {'pending','verified','not_applicable'}:
            value['technical_binding']={'state':binding['state']}
        else:
            raise ValueError('Explicit technical binding state required')
        value['physical_execution_approved']=False
        value['business_approved']=False
    # Legacy entries may have a separately stored literal statement.
    if isinstance(entry.get('statement'),str):
        value['statement']=project_content({'statement':entry['statement']})['statement']
    _check_public_values(value)
    return bounded_json(value)


def project_entries(entries):
    if not isinstance(entries,list) or len(entries)>50:
        raise ValueError('Semantic projection entry budget exceeds 50')
    projected=bounded_json([project_entry(entry) for entry in entries],byte_limit=262144)
    return {'entries':projected,'sha256':fingerprint(projected)}


def project_conflicts(conflicts):
    """Expose unresolved business alternatives without their private evidence."""
    if not isinstance(conflicts,list) or len(conflicts)>100:
        raise ValueError('Semantic conflict projection budget exceeds 100')
    public=[]
    for conflict in conflicts:
        if not isinstance(conflict,dict) or not {'term','kind','scope','entry_ids'}<=set(conflict):
            raise ValueError('Explicit business conflict identity required')
        row={key:conflict[key] for key in ('term','kind','scope','entry_ids','concept_id') if key in conflict}
        for key in ('term','kind','scope','concept_id'):
            if key not in row:continue
            nonempty_text(row[key],key)
            if _PRIVATE_PATH.search(row[key]):
                raise ValueError('Private filesystem path cannot enter semantic projection')
        if (not isinstance(row['entry_ids'],list) or not row['entry_ids'] or len(row['entry_ids'])>100):
            raise ValueError('Explicit bounded conflicting entry IDs required')
        for entry_id in row['entry_ids']:
            nonempty_text(entry_id,'entry_id')
            if _PRIVATE_PATH.search(entry_id):
                raise ValueError('Private filesystem path cannot enter semantic projection')
        public.append(row)
    return bounded_json(public,byte_limit=262144)
