"""Preserve receivable results and account for unknown aging explicitly.

Internal arithmetic is not independent financial validation or human approval.
No database access, policy publication or missing-value inference occurs here.
"""
from copy import deepcopy
from decimal import Decimal, InvalidOperation, localcontext
import hashlib
import json


def _number(value):
    if value is None or isinstance(value,bool):return None
    try:
        result=Decimal(str(value))
        return result if result.is_finite() else None
    except (InvalidOperation,ValueError):return None


def _text(value):
    return None if value is None or not str(value).strip() else str(value)


def _age(value):
    number=_number(value)
    return number if number is not None and number==number.to_integral_value() else None


def _bucket(days):
    return None if days is None else next((i for i,limit in enumerate([31,61,91,121]) if days<limit),4)


def _money(rows,field,prefix,complete,currency_known,tolerance):
    amounts=[_number(row.get(field)) for row in rows]
    ages=[_age(row.get('days')) for row in rows]
    def total(indices):
        values=[amounts[i] for i in indices]
        return None if any(v is None for v in values) else sum(values,Decimal(0))
    known=[i for i,d in enumerate(ages) if d is not None]
    unknown=[i for i,d in enumerate(ages) if d is None]
    whole=total(range(len(rows)));known_sum=total(known);unknown_sum=total(unknown)
    buckets=[total([i for i in known if _bucket(ages[i])==b]) for b in range(5)]
    legacy=[];mismatches=[]
    for index,row in enumerate(rows):
        values=[_number(row.get(prefix+str(b+1))) for b in range(5)]
        legacy.extend(values)
        if amounts[index] is None or any(v is None for v in values):continue
        wanted=_bucket(ages[index])
        if any(abs(v-(amounts[index] if b==wanted else Decimal(0)))>tolerance for b,v in enumerate(values)):
            mismatches.append(index)
    legacy_sum=None if any(v is None for v in legacy) else sum(legacy,Decimal(0))
    gap=None if whole is None or legacy_sum is None else whole-legacy_sum
    missing=sum(v is None for v in amounts)
    numeric_mismatch=gap is not None and unknown_sum is not None and abs(gap-unknown_sum)>tolerance
    if mismatches or numeric_mismatch:status='fail'
    elif not complete or not currency_known or missing or legacy_sum is None:status='inconclusive'
    else:status='pass'
    def string(value):return None if value is None else format(value,'f')
    result={'total':string(whole),'known_age':string(known_sum),'unknown_age':string(unknown_sum),
            'buckets':[string(v) for v in buckets],'existing_bucket_sum':string(legacy_sum),
            'existing_bucket_gap':string(gap),'known_value_subtotal':string(sum((v for v in amounts if v is not None),Decimal(0))),
            'missing_or_invalid_amount_rows':missing,'bucket_mismatch_rows':len(mismatches),
            'internal_check':status,'tolerance':str(tolerance),
            'meaning':'candidate arithmetic only; not independent balance, exchange-rate or business validation'}
    if not currency_known and field=='outstandingAmount':
        # Unknown currency labels may hide several incompatible units.
        for key in ['total','known_age','unknown_age','existing_bucket_sum','existing_bucket_gap','known_value_subtotal']:
            result[key]=None
        result['buckets']=[None]*5
    return result


def build_partial_receivables(execution,*,source_ref,tolerance='0.01',review=None):
    if not isinstance(source_ref,str) or not source_ref:raise ValueError('execution source reference required')
    if execution.get('status')!='succeeded':raise ValueError('successful execution required')
    rows=deepcopy(execution.get('rows'));columns=deepcopy(execution.get('columns'))
    if not isinstance(rows,list) or len(rows)>10000 or not isinstance(columns,list):raise ValueError('bounded rows and columns required')
    if execution.get('row_count')!=len(rows):raise ValueError('execution row count mismatch')
    if any(not isinstance(row,dict) for row in rows):raise ValueError('mapping rows required')
    allowed=_number(tolerance)
    if allowed is None or allowed<0:raise ValueError('finite nonnegative tolerance required')
    complete=execution.get('cap_reached') is False
    coverage={'rows':len(rows),'known_age_rows':0,'unknown_age_rows':0,'invalid_age_rows':0,
              'unknown_region_rows':0,'unknown_country_rows':0,'unknown_currency_rows':0,'negative_age_rows':0}
    annotations=[];groups={}
    for i,row in enumerate(rows):
        age=_age(row.get('days'));flags=[]
        if age is None:
            coverage['unknown_age_rows']+=1;flags.append('unknown_age')
            if row.get('days') is not None:
                coverage['invalid_age_rows']+=1;flags.append('invalid_age')
        else:
            coverage['known_age_rows']+=1
            if age<0:coverage['negative_age_rows']+=1;flags.append('negative_age')
        for field,key in [('area','region'),('country','country'),('cexchName','currency')]:
            if _text(row.get(field)) is None:coverage['unknown_'+key+'_rows']+=1;flags.append('unknown_'+key)
        for field in ['outstandingAmount','outstandingAmountRMB','iNatMoney']:
            if _number(row.get(field)) is None:flags.append('unverified_'+field)
        fingerprint=hashlib.sha256(json.dumps(row,ensure_ascii=False,sort_keys=True,default=str).encode()).hexdigest()
        annotations.append({'row_id':str(i+1)+'-'+fingerprint[:16],'row_index':i,'flags':flags,
                            'age_bucket':_bucket(age),'date_display':'日期未知' if age is None else str(row['days']),
                            'region_display':_text(row.get('area')) or '区域未维护'})
        groups.setdefault(_text(row.get('cexchName')),[]).append(row)
    currencies=[]
    with localcontext() as context:
        context.prec=60
        for currency,items in sorted(groups.items(),key=lambda p:p[0] or ''):
            currencies.append({'currency':currency,'currency_display':currency or '币种未知','rows':len(items),
              'amounts':{field:_money(items,field,prefix,complete,currency is not None,allowed)
                        for field,prefix in [('outstandingAmount','level'),('outstandingAmountRMB','levelRMB')]}})
    review=review or {}
    gate=review.get('review_agent_gate','inconclusive')
    if gate not in ['pass','fail','inconclusive']:gate='inconclusive'
    return {'format':'evoquery.partial-receivables','version':1,'source':{'execution_ref':source_ref,
             'sql_sha256':execution.get('sql_sha256'),'result_sha256':hashlib.sha256(json.dumps(execution,ensure_ascii=False,sort_keys=True,default=str).encode()).hexdigest()},
            'scope_status':'complete_bounded_result' if complete else 'bounded_preview','columns':columns,'rows':rows,
            'annotations':annotations,'coverage':coverage,'currencies':currencies,
            'pending_rows':[a for a in annotations if a['flags']],
            'approval':{'human':'pending','business_validation':gate,'policy_published':False},
            'disclosures':['原查询结果保留；展示层未补写日期、地区或金额。',
              '日期未知金额单列为未分类账龄，未计入任何已知账龄区间。',
              '各币种分别汇总，RMB折算、历史余额、筛选及iNatMoney口径仍待核实。',
              '内部金额守恒通过不等于独立Review或人工验收通过。']}
