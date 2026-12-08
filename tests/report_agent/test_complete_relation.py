from collections import Counter
import pytest
import sqlglot
from report_agent.evaluation import complete_relation as cr

C=[{'name':'name','type':'text'},{'name':'amount','type':'decimal'}]


def encode(tags):
    return ''.join(str(len(tag.encode('utf-16le')))+':'+tag for tag in tags).encode('utf-16le').hex().upper()


def test_exact_unicode_null_delimiters_and_large_values():
    value=':0 😀A\x00 ' + 'x'*9000
    key=encode(['1'+value,'0'])
    assert cr.decode_row(key,C)==[value,None]
    assert cr.decode_row(encode(['1','11.000']),C)==['','1.000']


@pytest.mark.parametrize('key',['', '00', 'GGGG',encode(['1a','0'])+'0000',encode(['1a'])])
def test_malformed_row_cannot_become_complete(key):
    with pytest.raises(ValueError):cr.decode_row(key,C)


def test_paging_retains_original_business_scope_and_options():
    tree=sqlglot.parse_one('WITH c AS (SELECT TOP(9) id FROM dbo.items ORDER BY id) SELECT TOP(7) id FROM c ORDER BY id OPTION(MAXRECURSION 9)',read='tsql')
    query=cr.build_page_query(tree,[{'name':'id','type':'integer'}],page_rows=2,after=encode(['10']))
    assert 'TOP 2' in query and 'TOP 7' in query and 'TOP 9' in query
    assert 'MAXRECURSION 9' in query and 'Latin1_General_BIN2' in query
    assert tree.sql(dialect='tsql').count('TOP')==2


def test_keyset_pages_complete_and_canonical_numeric_counts():
    data=sorted([(encode(['1a','11.00']),2),(encode(['1a','11.0']),3),(encode(['1b','0']),1)])
    calls=[]
    def fetch(query,limit):
        calls.append((query,limit));start=(len(calls)-1)*2
        return [{cr.KEY:k,cr.COUNT:str(n)} for k,n in data[start:start+2]]
    result=cr.collect_complete_relation(sqlglot.parse_one('SELECT name,amount FROM dbo.items',read='tsql'),C,fetch,page_rows=2,max_pages=3,expected_total=6)
    assert result['complete_relation']['exact_row_count']==6
    assert len(calls)==2 and all(n==2 for q,n in calls)
    schema,whole,fields=cr.exact_relation_counters(result)
    assert len(whole)==2 and max(whole.values())==5
    assert sum(fields['name'].values())==6
    assert result['complete_relation']['hash_equality_used'] is False


@pytest.mark.parametrize('failure',['count','repeat','cap','negative','overpage'])
def test_incomplete_or_changed_pages_never_certify(failure):
    calls=[]
    def fetch(query,limit):
        calls.append(query)
        if failure=='negative':return [{cr.KEY:encode(['1a','10']),cr.COUNT:'0'}]
        if failure=='overpage':return [{cr.KEY:encode(['1a','10']),cr.COUNT:'1'}]*2
        if failure=='repeat' or failure=='cap' or len(calls)==1:return [{cr.KEY:encode(['1a','10']),cr.COUNT:'1'}]
        return []
    with pytest.raises(ValueError):
        cr.collect_complete_relation(sqlglot.parse_one('SELECT name,amount FROM dbo.items',read='tsql'),C,fetch,page_rows=1,max_pages=1 if failure=='cap' else 3,expected_total=2)


def test_whole_rows_preserve_association_separately_from_marginals():
    a={'columns':C,'rows':[['a','1'],['b','2']]}
    b={'columns':C,'rows':[['a','2'],['b','1']]}
    sa,ra,fa=cr.exact_relation_counters(a);sb,rb,fb=cr.exact_relation_counters(b)
    assert sa==sb and fa==fb and ra!=rb


def test_forged_incomplete_multiplicity_proof_is_rejected():
    with pytest.raises(ValueError):cr.exact_relation_counters({'columns':C,'rows':[['a','1']],'row_multiplicities':[3]})


def test_generated_pages_pass_registered_gate_and_fixed_collation_only():
    from report_agent.execution.registered_namespaces import RegisteredNamespaceCatalog,validate_registered_read_only_sql
    from report_agent.execution.function_policy import validate_registered_functions
    r=[{'database':'w','schema':'dbo','table':'items','columns':[{'name':'id','type':'int','ordinal_position':1}],'source_sha256':'a'*64,'provenance':'synthetic'}]
    q=cr.build_page_query(sqlglot.parse_one('SELECT id FROM w.dbo.items',read='tsql'),[{'name':'id','type':'integer'}],page_rows=3,after=encode(['10']))
    validate_registered_read_only_sql(q,3,RegisteredNamespaceCatalog(r),default_database='w')
    with pytest.raises(ValueError):
        cr.build_page_query(sqlglot.parse_one('SELECT id FROM w.dbo.items',read='tsql'),C,page_rows=0)
    for name in ['Latin1_General_CI_AS','arbitrary_name']:
        with pytest.raises(Exception,match='collation'):
            validate_registered_functions(sqlglot.parse_one('SELECT code COLLATE '+name+' FROM dbo.items',read='tsql'))


def complete(columns, rows, counts):
    return {'columns':columns,'rows':rows,'row_multiplicities':counts,
        'complete_relation':{'policy':cr.POLICY,'complete':True,'exhaustion_observed':True,
            'independent_count_verified':True,'row_association_preserved':True,'hash_equality_used':False,
            'exact_row_count':sum(counts),
            'page_rows':2,'max_pages':10,'pages':max(1,(len(rows)+2)//2),'distinct_encoded_rows':len(rows)}}


def test_weighted_comparators_preserve_duplicate_counts_and_record_association():
    from report_agent.evaluation.field_accuracy import compare_fields
    from report_agent.evaluation.result_equivalence import compare_receipts
    ctx={'target_id':'synthetic','data_version':'v','parameters':{}}
    def receipt(sha,table):return {'cpt_sha256':sha,'context':ctx,'complete':True,'truncated':False,'views':{'ds':table}}
    a=receipt('a',complete(C,[['a','1'],['b','2']],[3000,3000]))
    b=receipt('b',complete(C,[['a','2'],['b','1']],[3000,3000]))
    options=dict(reference_sha='a',candidate_sha='b',context=ctx,views=[{'id':'ds'}],max_rows=2)
    result=compare_fields(a,b,**options)
    assert result['field_accuracy']==100
    assert result['views'][0]['comparison_scope']=='column_multiset_only'
    strict=compare_receipts(a,b,**options)
    assert strict['score']==0 and strict['views'][0]['reference_rows']==6000
    b['views']['ds']=complete(C,[['a','1'],['b','2']],[3000,2999])
    assert compare_fields(a,b,**options)['field_accuracy']==0
    assert compare_receipts(a,b,**options)['score']==0
    b['views']['ds']=complete(C,[['a','1'],['b','2']],[3000,3000])
    assert compare_receipts(a,b,**options)['score']==100
    assert compare_fields(a,b,**dict(options,views=[{'id':'ds','keys':['name']}]))['field_accuracy'] is None


def test_full_distinct_pages_can_exceed_perpage_rows_but_not_proof_budget():
    from report_agent.evaluation.result_equivalence import _table
    t=complete(C,[[str(i),'1'] for i in range(5)],[1]*5)
    assert sum(_table(t,2)[1].values())==5
    t['complete_relation']['pages']=1
    with pytest.raises(ValueError):_table(t,2)


def test_reference_only_scope_requires_frozen_actual_absence(tmp_path):
    from report_agent.evaluation.view_scope import reference_only_scope
    import hashlib
    def artifact(name,datasets):
        p=tmp_path/name;p.write_text('<WorkBook><TableDataMap>'+''.join('<TableData name="'+n+'"/>' for n in datasets)+'</TableDataMap></WorkBook>')
        return str(p),hashlib.sha256(p.read_bytes()).hexdigest()
    r,rh=artifact('r.cpt',['ds1','ds4']);c,ch=artifact('c.cpt',['ds1'])
    spec={'id':'ds4','reference_scope':'reference_only','reference_dataset':'ds4','candidate_dataset':None,'candidate_absence_reason':'full frozen candidate inventory excludes authored lookup'}
    proof=reference_only_scope(spec,reference_cpt=r,reference_sha256=rh,candidate_cpt=c,candidate_sha256=ch)
    assert proof['candidate_absence_verified'] and not proof['denominator_verified']
    with pytest.raises(ValueError):reference_only_scope(dict(spec,reference_dataset='ds1'),reference_cpt=r,reference_sha256=rh,candidate_cpt=c,candidate_sha256=ch)
    with pytest.raises(ValueError):reference_only_scope(spec,reference_cpt=r,reference_sha256='x'*64,candidate_cpt=c,candidate_sha256=ch)


def test_missing_reference_field_closure_does_not_guess_same_name_dataset(tmp_path):
    from report_agent.evaluation.view_scope import candidate_field_absence_scope
    import hashlib
    def artifact(name,datasets):
        p=tmp_path/name;p.write_text('<WorkBook><TableDataMap>'+''.join('<TableData name="'+n+'"><Connection><DatabaseName>registered</DatabaseName></Connection><Query>SELECT value AS '+alias+' FROM dbo.items</Query></TableData>' for n,alias in datasets)+'</TableDataMap></WorkBook>')
        return str(p),hashlib.sha256(p.read_bytes()).hexdigest()
    r,rh=artifact('r.cpt',[('ds2','required')]);c,ch=artifact('c.cpt',[('ds1','different'),('ds2','unrelated')])
    spec={'id':'lookup','reference_scope':'missing_reference_fields','reference_dataset':'ds2','candidate_dataset':None,'candidate_absence_reason':'all candidate query interfaces independently resolved'}
    calls=[]
    def resolve(query,connection,name):
        calls.append(name)
        return [{'name':query.split(' AS ')[1].split(' FROM')[0],'type':'text'}]
    args=dict(reference_cpt=r,reference_sha256=rh,candidate_cpt=c,candidate_sha256=ch,reference_columns=[{'name':'required','type':'text'}],resolve_columns=resolve)
    proof=candidate_field_absence_scope(spec,**args)
    assert calls==['ds1','ds2'] and proof['missing_reference_fields']==['required']
    with pytest.raises(ValueError):candidate_field_absence_scope(spec,**dict(args,reference_columns=[{'name':'unrelated','type':'text'}]))
    with pytest.raises(ValueError):candidate_field_absence_scope(spec,**dict(args,resolve_columns=lambda *a:[]))
    def fail(*a):raise ValueError('unknown physical/star contract')
    with pytest.raises(ValueError):candidate_field_absence_scope(spec,**dict(args,resolve_columns=fail))
