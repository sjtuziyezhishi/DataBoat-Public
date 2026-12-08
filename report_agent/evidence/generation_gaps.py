"""Preserve model-reported evidence gaps as source-only investigation requests.

These decisions describe what the model says it could not establish. They are
neither a database measurement nor a verdict that a mapping is correct/incorrect.
Only designated artifact fields are interpreted; exception text is never evidence.
"""
from copy import deepcopy
from dataclasses import asdict, is_dataclass
from enum import Enum
import hashlib
import json
import re
from collections.abc import Mapping

from report_agent.agents.base import RetryableGenerationError

POLICY = 'source_only_generation_gap_v1'
_UNCERTAIN = re.compile(
    r'\b(?:missing|lack(?:ing|s)?|unknown|unverified|unresolved|unavailable|'
    r'insufficient|uncertain|unsupported|assum(?:e|ed|ing|ption)|guess(?:ed|ing)?|'
    r'cannot|unable|not\s+(?:been\s+)?(?:verified|established|available|known|provided))\b'
    r'|缺少|缺失|缺乏|不足|未知|未验证|未经验证|未核验|未确认|无法|不能|不确定|假设|猜测', re.I)
_KINDS = (
    ('status_semantics_unverified', 'status', r'\b(?:status|state|approv\w*|verif\w*|audit\w*)\b|状态|审核|审批|口径'),
    ('population_evidence_missing', 'population', r'\b(?:population|header|line|transaction\w*|purchase[- ]order|document|fact\s+table)\b|主体|人群|头表|行表|采购订单|业务表|明细表|单据'),
    ('relation_evidence_missing', 'relation', r'\b(?:join|relation\w*|foreign[- ]key|key\s+path|link\w*)\b|关联|关系|联接|连接|外键|路径'),
    ('predicate_evidence_missing', 'predicate', r'\b(?:predicate|filter|date|organi[sz]ation|scope)\b|过滤|筛选|日期|组织|范围'),
    ('mapping_evidence_missing', 'mapping', r'\b(?:mapping|equivalen\w*|currency|field|column|table|schema)\b|映射|等价|币种|字段|列名|表名|结构'),
)



def _uncertain_clauses(message):
    # Avoid turning an explicit denial of a gap into a new gap. This is a
    # conservative annotation of model text, not semantic acceptance of SQL.
    for clause in re.split(r'[.;,。；，]|\b(?:but|however)\b',message,flags=re.I):
        clause=re.sub(r'\bno\s+(?:known\s+)?(?:missing|unresolved|unverified|unknown|unsupported)\b[^.;,。；，]*','',clause,flags=re.I)
        clause=re.sub(r'\b(?:not|never)\s+(?:assumed|guessed)(?:\s+(?:or|and)\s+(?:assumed|guessed))*\b','',clause,flags=re.I)
        clause=re.sub(r'(?:没有|不存在)(?:缺失|缺少|未知|未验证|未经验证)','',clause)
        if _UNCERTAIN.search(clause):yield clause


def _plain(value):
    if value is None or isinstance(value, (str, int, float, bool)): return value
    if isinstance(value, Enum): return value.value
    if is_dataclass(value): return _plain(asdict(value))
    if isinstance(value, Mapping): return {str(k): _plain(v) for k,v in value.items()}
    if isinstance(value, (tuple,list)): return [_plain(v) for v in value]
    if hasattr(value, 'to_dict'): return _plain(value.to_dict())
    raise TypeError('Unsupported structured generation artifact')


def _raw_artifact(error, output):
    if output is not None: return _plain(output)
    if error is None: return None
    for name in ('rejected_artifact','last_rejected_artifact','artifact'):
        value=getattr(error,name,None)
        if value is not None: return _plain(value)
    return None



def validator_failure(validation_error):
    """Classify an explicitly supplied validator rejection, never exception text.

    The raw validator message remains separate from model-reported conditions.
    A message category is diagnostic provenance, not a verdict about whether the
    model or framework is wrong, nor proof of capacity or business correctness.
    """
    if not isinstance(validation_error,str) or not validation_error:return None
    message=validation_error
    if message.startswith(('missing source output columns:','unexpected source output columns:',
            'unable to derive outer SELECT output contract',
            'unable to expand physical source SELECT star without source schema')):
        category='output_contract'
    elif re.search(r'\bsql must be (?:a )?non-empty(?: string)?',message):category='empty_sql'
    elif message.startswith('only SELECT or WITH queries are allowed'):category='readonly_statement_kind'
    elif message.startswith('SQL comments require an AST safety validator'):category='comments_ast_safety'
    elif message.startswith('Projection normalization requires one SELECT'):category='projection_statement_shape'
    elif 'identity drift' in message or 'context drift' in message:category='identity_context'
    elif any(term in message for term in ('not authorized','outside catalog','outside live physical',
             'exceeds live physical','physical schema','physical identifier')):category='physical_identifier'
    elif any(term in message for term in ('supporting evidence','evidence reference','evidence_refs',
             'factual citation','schema citation')):category='evidence_provenance'
    elif 'parameter' in message.casefold():category='parameter_contract'
    elif message.startswith(('object keys mismatch','unsupported SQL dialect','unsupported source_mode',
             'unsupported target_system')) or 'must be an array' in message or 'must be an object' in message:
        category='codec_schema'
    else:category='unknown_validator_rejection'
    return {'category':category,'validation_error':message,
        'validation_error_sha256':hashlib.sha256(message.encode()).hexdigest(),
        'origin':'explicit_generation_validator_rejection',
        'classification_scope':'message category only; not a model/framework root-cause verdict',
        'model_capacity_established':False,'business_correctness_established':False}


def generation_gap(error=None, *, output=None, source=None):
    """Return a structured pending decision without rewriting SQL or claims.

    ``output`` accepts a raw model JSON object, decoded candidate or bundle.
    ``error`` may carry a rejected artifact and model usages. The source argument
    contributes only identity/hash fields, never arbitrary configuration values.
    No query executes here and no lexical finding establishes business semantics.
    """
    raw=_raw_artifact(error,output)
    artifact=raw if isinstance(raw,dict) else {}
    sql_candidate=artifact.get('sql_candidate',artifact)
    sql=sql_candidate.get('sql') if isinstance(sql_candidate,dict) else None
    review=artifact.get('review_evidence') or {}
    trace=artifact.get('decision_trace') or {}
    claims=trace.get('claims',[]) if isinstance(trace,dict) else []
    messages=[]
    for claim in claims if isinstance(claims,list) else []:
        if isinstance(claim,dict) and isinstance(claim.get('claim'),str):
            refs=claim.get('evidence_refs',[])
            messages.append(('decision_trace',claim['claim'],refs if isinstance(refs,list) else [],claim.get('severity')))
    containers=[('sql_candidate.assumptions',sql_candidate,'assumptions'),
                ('review_evidence.notes',review,'notes'),
                ('review_evidence.checks',review,'checks'),
                ('warnings',artifact,'warnings'),('unresolved_questions',artifact,'unresolved_questions')]
    for origin,container,key in containers:
        values=container.get(key,[]) if isinstance(container,dict) else []
        if isinstance(values,list):
            messages.extend((origin,v,[],'warning') for v in values if isinstance(v,str))
    hypotheses=(artifact.get('query_plan') or {}).get('identifier_hypotheses',[]) if isinstance(artifact.get('query_plan',{}),dict) else []
    hypothesis_requests=[]
    for hypothesis in hypotheses if isinstance(hypotheses,list) else []:
        if not isinstance(hypothesis,dict):continue
        rationale=hypothesis.get('rationale',''); refs=hypothesis.get('evidence_refs',[])
        if not isinstance(rationale,str):continue
        messages.append(('query_plan.identifier_hypotheses.rationale',rationale,refs if isinstance(refs,list) else [],'warning'))
        # A low confidence label is already an explicit model uncertainty signal.
        # A measured/observed claim without an unresolved clause is retained in
        # the raw artifact; this helper does not certify that claim or receipt.
        if hypothesis.get('confidence')=='low' and not list(_uncertain_clauses(rationale)) and not re.search(
                r'\b(?:measured|observed|verified)\b|已测|实测|已验证|已核验',rationale,re.I):
            kind={'join_key':'relation','filter':'predicate','date':'predicate'}.get(hypothesis.get('role'),'mapping')
            hypothesis_requests.append({'code':kind+'_evidence_unverified_hypothesis','kind':kind,
                'message':rationale,'evidence_refs':[v for v in refs if isinstance(v,str)] if isinstance(refs,list) else [],
                'origin':'query_plan.identifier_hypotheses','reported_severity':'warning',
                'basis':'model_reported_low_confidence_hypothesis','requires_measurement':True,'business_approved':False})
    conditions=hypothesis_requests;seen=set()
    for origin,message,refs,severity in messages:
        clauses=list(_uncertain_clauses(message))
        if not clauses:continue
        kinds=[(code,kind) for code,kind,pattern in _KINDS if any(re.search(pattern,c,re.I) for c in clauses)]
        if not kinds:kinds=[('generation_evidence_unresolved','evidence')]
        # Status and purchase relationship can coexist; each is a request to
        # investigate, never an automatic claim that a particular join is valid.
        for code,kind in kinds:
            identity=(code,message,origin)
            if identity in seen:continue
            seen.add(identity)
            conditions.append({'code':code,'kind':kind,'message':message,
                'evidence_refs':[v for v in refs if isinstance(v,str)],'origin':origin,
                'reported_severity':severity,'basis':'model_reported_unresolved_evidence',
                'requires_measurement':True,'business_approved':False})
    usages=getattr(error,'usages',()) if error is not None else ()
    if not usages and error is not None and getattr(error,'usage',None) is not None:
        usages=(error.usage,)
    source=source if isinstance(source,Mapping) else {}
    source_identity={key:_plain(source[key]) for key in ('dataset_id','dataset_name','source_sql_sha256','source_cpt_sha256')
                     if key in source and isinstance(source[key],str)}
    validation_error=getattr(error,'validation_error',None) if error is not None else None
    failure=validator_failure(validation_error)
    encoded=json.dumps(raw,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False)
    return {'policy':POLICY,'state':'pending_evidence' if conditions else 'no_explicit_evidence_gap',
        'conditions':conditions,'decision_trace':deepcopy(trace),
        'review_verdict':review.get('verdict') if isinstance(review,dict) else None,
        'rejected_artifact':deepcopy(raw),'artifact_sha256':hashlib.sha256(encoded.encode()).hexdigest(),
        'sql_present':isinstance(sql,str) and bool(sql.strip()),'source_identity':source_identity,
        'error_type':type(error).__name__ if error is not None else None,
        'validation_error':validation_error if failure is not None else None,'validator_failure':failure,
        'usages':[_plain(v) for v in usages],
        'usage_complete':getattr(error,'usage_complete',False) if error is not None else None,
        'database_measured':False,'business_approved':False}


class GenerationEvidenceGap(RetryableGenerationError):
    """A rejected model artifact explicitly reports unestablished evidence."""
    def __init__(self, *, artifact, usage=None, raw_artifact=None, validation_error=''):
        raw=artifact if raw_artifact is None else raw_artifact
        decision=generation_gap(output=raw)
        if not decision['conditions']:raise ValueError('Explicit model evidence gap required')
        super().__init__('Generation requires source-only evidence investigation', usage=usage,
            artifact=artifact,validation_error=validation_error or 'source_only_evidence_gap_requires_preparation')
        self.rejected_artifact=raw
        self.gap_decision=generation_gap(self)
