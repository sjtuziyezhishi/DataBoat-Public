"""Versioned alternatives for a rejected choice, independent of saved approvals."""
from report_agent.requirements.contracts import artifact_hash
from report_agent.requirements.field_selection import column_options
from report_agent.requirements.workflow import _client, _read, _write


def result_path(root, answer_sha):
    return root/'field-refinements'/(answer_sha+'.json')


def replacement_fields(root, fields, selection):
    answers=selection['roles'].get('it',{})
    result=[]
    for field in fields:
        response=answers.get(field['field_id'],{})
        if response.get('decision')=='rejected':
            path=result_path(root,response['sha256'])
            if path.is_file():
                replacement=_read(path)
                field={**field,'alternatives':replacement['alternatives'],
                       'recommendation_pending':replacement['pending'],'refinement_status':replacement['state']}
            else:
                scheduled=(root/'field-rejections'/(response['sha256']+'.json')).is_file()
                field={**field,'alternatives':[],'refinement_status':'queued' if scheduled else 'unresolved'}
        result.append(field)
    return result


def find_alternatives(root, requirement, candidate, job, rejection):
    from report_agent.requirements.generation import recommend_fields
    answer_sha=rejection['answer_sha256']
    result=result_path(root,answer_sha)
    if result.exists():
        return _read(result)
    field=next(item for item in candidate['fields'] if item['field_id']==rejection['field_id'])
    rejected=set(rejection['excluded_refs'])
    options={row['ref_id']:row for row in column_options(candidate)}
    retained=[option for option in field['alternatives']
              if option['ref_id'] not in rejected and option.get('recommendation_origin')=='agent']
    if retained:
        record={'state':'ready','alternatives':retained,'pending':[],
                'origin':'existing_ranked_alternatives'}
    elif job.get('model'):
        req={k:v for k,v in requirement.items() if k!='sha256'}
        req['fields']=[item for item in req['fields'] if item['id']==field['field_id']]
        req['metrics']=[]
        scoped={**candidate,'fields':[field],'requirement_sha256':artifact_hash(req)}
        scoped['sha256']=artifact_hash(scoped)
        work=root/'field-refinement-attempts'/answer_sha
        attempt=work/'started.json'
        if attempt.exists():
            return {'state':'unresolved','alternatives':[],'pending':['已记录上次重搜请求，结果未得到确认。']}
        _write(attempt,{'answer_sha256':answer_sha})
        try:
            proposal=recommend_fields(req,scoped,_client(job,work),excluded_refs=rejected)['fields'][0]
            is_lead=proposal.get('suggestion_kind')=='investigation'
            ranked=[{**options[entry['ref_id']],'reason':entry['reason'],'rank':i+1,
                     'recommendation_origin':'catalog_investigation' if is_lead else 'agent'}
                    for i,entry in enumerate(proposal['candidates'])]
            record={'state':'investigation' if is_lead else 'ready' if ranked else 'unresolved',
                    'alternatives':ranked,'pending':proposal['pending'],'origin':'agent_rescan'}
        except Exception as exc:
            _write(work/'diagnostic.json',{'error_type':type(exc).__name__})
            record={'state':'unresolved','alternatives':[],'pending':['本轮重搜未找到可确认的替代字段。']}
    else:
        record={'state':'unresolved','alternatives':[],'pending':['当前候选没有可确认的替代字段。']}
    _write(result,record)
    return record
