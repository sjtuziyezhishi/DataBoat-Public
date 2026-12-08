"""Private, measured organization fence for bounded sample execution only."""
import json
import re
from pathlib import Path
from report_agent.requirements.contracts import artifact_hash


def verified_sample_scope(job,requirement,runtime):
    binding=job['sample_scope_evidence'];evidence=json.loads(Path(binding['file']).read_text(encoding='utf8'))
    if (artifact_hash(evidence)!=binding['sha256'] or evidence['requirement_sha256']!=artifact_hash(requirement)
            or evidence['runtime_sha256']!=artifact_hash(runtime)):
        raise ValueError('Measured scope binding changed')
    policy=evidence['scope_policy'];scope=requirement['scope'][policy['scope']]
    if (scope.get('state')!='confirmed' or scope['value']!=evidence['organization']
            or job['parameters'][policy['parameter']]!=scope['value']):
        raise ValueError('Measured scope differs from requested organization')
    rows=evidence['observed_scope']
    proof=evidence.get('scope_lineage') or {}
    code_only=(proof.get('view_table')==policy['table'] and proof.get('output_column')==policy['column']
               and isinstance(proof.get('source_ref'),str) and proof['source_ref'].startswith('schema:u9:column:')
               and bool(re.fullmatch('[a-f0-9]{64}',proof.get('definition_sha256',''))))
    if not rows or any(r.get(policy['column'])!=scope['value'] or (not code_only and not r.get('orgName')) for r in rows):
        raise ValueError('Measured organization correspondence required')
    return dict(policy,measurement_sha256=binding['sha256'])


def measure_flat_sample_scope(job,requirement,runtime,candidate,root):
    """Measure a declared org code/name on one registered source; never invent joins."""
    contract=candidate.get('query_contract') or {}
    joined=bool(contract.get('required_joins'))
    resolution=candidate.get('execution_resolution') or {}
    if joined and (not resolution.get('new_joins') or len(resolution.get('join_keys',[]))!=len(contract['required_joins'])):return None
    if not contract.get('resources'):return None
    if requirement.get('scope',{}).get('organization',{}).get('state')!='confirmed':return None
    org=requirement['scope']['organization']['value']
    if job.get('parameters',{}).get('org')!=org or not isinstance(org,str):return None
    if joined:
        import sqlglot
        from sqlglot import exp
        source=sqlglot.parse_one('SELECT 1 FROM '+contract['source_expression'],read='tsql').args['from_'].this
        bases=[r for r in contract['resources'] if (r['database'].casefold(),r['schema'].casefold(),r['table'].casefold())==((source.catalog or contract.get('database','')).casefold(),(source.db or 'dbo').casefold(),source.name.casefold())]
        if len(bases)!=1:return None
        resource=bases[0]
    else:
        if len(contract['resources'])!=1:return None
        resource=contract['resources'][0]
    if resource not in runtime['resources']:raise ValueError('Sample source no longer registered')
    names={c['name'].casefold():c['name'] for c in resource['columns']}
    if 'orgcode' not in names:return None
    from report_agent.requirements.execution import native_fetcher
    def quoted(s):return '['+s.replace(']',']]')+']'
    table='.'.join(resource[k] for k in ('database','schema','table'))
    proof=resolution.get('scope_lineage') or {}
    code_only=('orgname' not in names and proof.get('view_table')==table and proof.get('output_column')==names['orgcode']
               and isinstance(proof.get('source_ref'),str) and proof['source_ref'].startswith('schema:u9:column:')
               and bool(re.fullmatch('[a-f0-9]{64}',proof.get('definition_sha256',''))))
    if 'orgname' not in names and not code_only:return None
    physical='.'.join(quoted(resource[k]) for k in ('database','schema','table'))
    code=quoted(names['orgcode']);name_part='' if code_only else ',s.'+quoted(names['orgname'])+' AS orgName'
    limit=1 if code_only else 5
    sql=("SELECT TOP (1) s." if code_only else "SELECT DISTINCT TOP (5) s.")+code+" AS orgCode"+name_part+" FROM "+physical+" AS s WHERE s."+code+"=N'"+org.replace("'","''")+"'"
    fetch=native_fetcher(runtime);join_measurements=[]
    for key in resolution.get('join_keys',[]) if joined else []:
        target=[r for r in contract['resources'] if '.'.join(r[k] for k in ('database','schema','table')).casefold()==key['table'].casefold()]
        if len(target)!=1 or not any(c['name'].casefold()==key['column'].casefold() for c in target[0]['columns']):raise ValueError('Unregistered join key')
        target_sql='.'.join(quoted(target[0][k]) for k in ('database','schema','table'));column=quoted(key['column'])
        query='SELECT TOP (1) '+column+', COUNT_BIG(*) AS duplicate_count FROM '+target_sql+' WHERE '+column+' IS NOT NULL GROUP BY '+column+' HAVING COUNT_BIG(*)>1'
        if fetch(query,1):raise ValueError('Join lookup key is not unique')
        join_measurements.append({'table':key['table'],'column':key['column'],'query_sha256':artifact_hash({'sql':query}),'unique_nonnull':True})
    rows=fetch(sql,limit)
    if not rows or any(r.get('orgCode')!=org or (not code_only and not r.get('orgName')) for r in rows):return None
    # Preserve the physical column name in the measured evidence.
    observed=[{names['orgcode']:r['orgCode'],**({} if code_only else {'orgName':r['orgName']})} for r in rows]
    evidence={'requirement_sha256':artifact_hash(requirement),'runtime_sha256':artifact_hash(runtime),
        'organization':org,'scope_policy':{'scope':'organization','parameter':'org','table':table,'column':names['orgcode']},
        'observed_scope':observed,'query_sha256':artifact_hash({'sql':sql}),'business_approved':False}
    if code_only:evidence['scope_lineage']=proof
    if joined:
        evidence['scope_policy']['join_contract_sha256']=artifact_hash(contract)
        evidence['join_measurements']=join_measurements
    file=Path(root)/('sample-scope-'+artifact_hash(evidence)+'.json')
    if not file.exists():file.write_text(json.dumps(evidence,ensure_ascii=True,indent=2),encoding='utf8');file.chmod(0o600)
    return {'file':str(file),'sha256':artifact_hash(evidence)}
