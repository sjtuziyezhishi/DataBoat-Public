"""Map public planning issues to fields without attributing global failures by guess."""
import re


def planning_details(root, requirement, candidate):
    from report_agent.requirements.generation import _expression
    from report_agent.requirements.partial_preview import load_planning_draft
    from report_agent.requirements.workflow import _read
    from sqlglot import exp

    key = candidate['sha256']
    record = load_planning_draft(root, requirement, candidate)
    attempt = root/('planning-'+key+'.attempt.json')
    failure = _read(attempt) if attempt.is_file() else {}
    existing = failure.get('field_issues', []) if (
        failure.get('candidate_sha256') == key and failure.get('state') == 'rejected') else []
    if record is None:
        return existing
    plan = record['plan']
    projections = {item['field_id']: item for item in plan['projections']}
    source_tables = {item['table'].casefold().replace('[', '').replace(']', '') for item in [plan['source'], *plan['joins']]}
    details = {}
    for field in requirement['fields']:
        key = field['id']
        ref = candidate.get('selected_fields', {}).get(key, '').removeprefix('schema:u9:column:')
        owner = ref.rpartition('.')[0].casefold()
        projection = projections.get(key)
        try:
            placeholder = bool(projection) and isinstance(_expression(projection['expression'], allow_aggregate=True), exp.Null)
        except ValueError:
            placeholder = True
        if key in record['exclusions']:
            reason = record['exclusions'][key]
        elif not projection or placeholder:
            joined = any(table == owner or table.endswith('.'+owner) for table in source_tables if owner)
            reason = '方案没有生成该字段的取数表达式'
            if owner and not joined:
                reason += '；需核查当前主表与 '+ref.rpartition('.')[0]+' 的关联键及明细粒度'
        else:
            continue
        details[key] = {'field_id': key, 'severity': 'error',
                        'message': field['label']+'（'+ref+'）：'+reason+'。'}
    return [*details.values(), *(issue for issue in existing if issue.get('field_id') not in details)]


def retrieval_diagnostic(code, *, sqlstate=None):
    messages = {
        'no_bound_plan': '方案生成阶段未产生可验证的查询。后台需检查本次规划回执；字段标注已保留。',
        'no_source_table': '方案没有确定主表。后台需确认主表及选定字段的来源。',
        'grouped_result_unverified': '方案涉及汇总或去重；缺失字段会改变汇总口径，需要核验分组键或计算依赖后再取数。',
        'organization_binding_missing': '组织参数与这次报表已确认的组织值未建立一致绑定，查询尚未执行。',
        'projection_binding_invalid': '查询列与保存的字段 ID 不一致或重复；后台需重新编译当前方案。',
        'no_verified_projections': '方案没有可验证的直接取数列，或字段依赖未实现的计算；查询尚未执行。',
        'reduced_plan_rejected': '可取列的查询在注册表或 SQL 校验阶段被拒绝；后台需核对来源表、列及表达式。',
        'technical_proof_missing': '现有证据无法验证方案中的连接条件或组织过滤列；未执行该查询。',
        'scoped_recovery': '已执行限定组织的只读样本查询。缺少取数依据的列标为「未取数」，不能提交为完整报表。',
        'scoped_organization_recovery': '原方案缺少组织过滤，后台依据视图定义补齐关联并核验组织编码与新增关联键后，已执行限定本组织的真实样本查询。',
        'scoped_join_subset': '已按原组织范围取得主表及已核实来源的真实样本。缺少证据的可选关联未执行，依赖这些关联的字段标为「未取数」。',
        'registered_source_preview': '样本按已核验的组织与明细键只读取数。下方逐字段说明取数口径和覆盖范围，完整业务报表仍待验收。',
        'verified_saved_source_lookup': '按本次保存的来源补充了已核验的跨表字段。没有唯一关联值的记录留空，保留原报表行数。',
        'query_timeout': '只读查询超时。后台需检查同一组织范围内的查询性能及数据库响应。',
        'query_connection': '只读连接未能完成。后台需检查数据源连接、转发及驱动。',
        'query_permission': '数据库登录或读取权限未通过。后台需核对该数据源的只读账号与授权范围。',
        'query_identifier': '数据库未能解析计划中的表或列。后台需比对实际数据源与已登记目录。',
        'query_execution': '只读执行或结果校验未完成。后台需根据本次执行回执定位失败阶段。',
        'generation_interrupted': '生成作业在正常交付前中断。后台需根据此任务的作业记录定位，原字段标注已保留。',
    }
    return {'code': code, 'message': messages[code]+('（SQLSTATE '+sqlstate+'）' if sqlstate else '')}


def execution_diagnostic(exc):
    state = exc.args[0] if exc.args and isinstance(exc.args[0], str) else ''
    state = state if re.fullmatch('[A-Z0-9]{5}', state) else None
    code = ('query_timeout' if isinstance(exc, TimeoutError) or state in {'HYT00','HYT01','S1T00'} else
            'query_connection' if state and state.startswith('08') else
            'query_permission' if state in {'28000', '42501'} else
            'query_identifier' if state in {'42S02', '42S22'} else 'query_execution')
    return retrieval_diagnostic(code, sqlstate=state)


def field_diagnostics(requirement, candidate, issues):
    fields=requirement.get('fields',[])
    selected=(candidate or {}).get('selected_fields',{})
    result={};report=[]
    for issue in issues:
        text=issue if isinstance(issue,str) else issue.get('message') or issue.get('text') or ''
        if not text:continue
        ids=set()
        if isinstance(issue,dict):
            ids.update(issue.get('field_ids') or [])
            if issue.get('field_id'):ids.add(issue['field_id'])
        for f in fields:
            ref=selected.get(f['id'])
            if ref and re.search(re.escape(ref)+r'(?![\w.])',text,re.I):ids.add(f['id'])
        # Prefer the longest business labels; “量” must not match “数量”.
        if not ids:
            matches=[f for f in fields if f['label'] and f['label'] in text]
            for f in matches:
                if not any(f['label']!=g['label'] and f['label'] in g['label'] for g in matches):ids.add(f['id'])
        matched=[f for f in fields if f['id'] in ids]
        if not matched:
            if text not in report:report.append(text)
            continue
        severity='error' if isinstance(issue,dict) and issue.get('severity')=='error' else 'warning'
        for f in matched:
            row=result.setdefault(f['id'],dict(field_id=f['id'],label=f['label'],severity=severity,messages=[]))
            if severity=='error':row['severity']='error'
            if text not in row['messages']:row['messages'].append(text)
    return {'fields':[result[f['id']] for f in fields if f['id'] in result],'report':report}
