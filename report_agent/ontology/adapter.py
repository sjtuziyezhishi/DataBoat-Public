"""Native exported meaning -> source-bound proposed context, not certification."""
import hashlib
import json
import re


def _hash(v):
    return hashlib.sha256(json.dumps(v,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()


def native_context(document,bindings,known_refs,catalog_hash,*,source_bindings):
    if not catalog_hash:raise ValueError('frozen physical catalog hash required')
    if not set(bindings.values()).issubset(known_refs):raise ValueError('binding outside frozen physical catalog')
    if len(set(bindings.values()))!=len(bindings):raise ValueError('ambiguous physical bindings')
    ids=set();tables={};columns={}
    def identity(item):
        value=item.get('id')
        if not isinstance(value,str) or not value or value in ids:raise ValueError('missing or duplicate native identity')
        ids.add(value);return value
    data=document.get('data_layer')
    semantic=document.get('semantic_layer')
    if not isinstance(data,dict) or not isinstance(semantic,dict):raise ValueError('native data_layer/semantic_layer required')
    for db in data.get('databases',[]):
        dbid=identity(db)
        source=source_bindings.get(dbid)
        if not source or source.get('catalog_hash')!=catalog_hash:
            raise ValueError('unmapped database or source catalog mismatch')
        prefix=source.get('column_ref_prefix','')
        if not re.fullmatch(r'schema:[A-Za-z0-9_-]+:column:',prefix):
            raise ValueError('invalid source reference namespace')
        for schema in db.get('schemas',[]):
            identity(schema)
            physical_schema=source.get('schema_map',{}).get(schema.get('name'))
            if not isinstance(physical_schema,str) or not physical_schema:
                raise ValueError('unmapped native schema')
            for table in schema.get('tables',[]):
                tid=identity(table);tables[tid]=table['name']
                for column in table.get('columns',[]):
                    cid=identity(column);columns[cid]=(tid,column['name'],prefix+physical_schema+'.'+table['name']+'.'+column['name'])
    if not tables:raise ValueError('empty native physical catalog')
    if not set(bindings).issubset(columns):raise ValueError('binding references unknown native column')
    for cid,ref in bindings.items():
        if ref!=columns[cid][2]:
            raise ValueError('physical binding does not match database/schema/table/column scope')
    by_name={(tid,name):cid for cid,(tid,name,_) in columns.items()}
    relationships=[]
    for join in data.get('joins',[]):
        source=join.get('source_table_id');target=join.get('target_table_id')
        if source not in tables or target not in tables:raise ValueError('unknown join table')
        pairs=[]
        for pair in join.get('join_columns',[]):
            left=by_name.get((source,pair.get('source')))
            right=by_name.get((target,pair.get('target')))
            if left not in bindings or right not in bindings:raise ValueError('unknown or unbound join column')
            pairs.append({'source_ref':bindings[left],'target_ref':bindings[right]})
        if not pairs:raise ValueError('join requires bound columns')
        relationships.append({'source_table':tables[source],'target_table':tables[target],
            'column_pairs':pairs,'status':'proposed','cardinality':'not_measured'})
    terms=[]
    for term in semantic.get('terms',[]):
        tid=identity(term)
        if not set(term.get('represents',[])).issubset(tables):raise ValueError('unknown represented table')
        refs=[]
        for attr in term.get('columns_attributes',[]):
            identity(attr);cid=attr.get('column_id')
            if cid not in columns or cid not in bindings:raise ValueError('unbound or unknown term column')
            refs.append(bindings[cid])
        terms.append({'native_id':tid,'name':term.get('name',''),'column_refs':sorted(set(refs)),
            'represents':list(term.get('represents',[])),'status':'proposed',
            'reason':'native export alone does not certify business meaning'})
    value={'source_format':'nvidia-auto-ontology-native-export',
        'runtime_provenance':'caller must bind a genuine readback receipt; not verified by this parser',
        'catalog_hash':catalog_hash,
        'native_document_hash':_hash(document),'manager_candidates':terms,
        'manager_relationships':relationships,
        'certified_mappings':[],'sql_executed':False,'enterprise_database_accessed':False,
        'sql_attribute_policy':'not executed; requires separate safety and business review',
        'relationship_policy':'native joins are proposals, not measured cardinality guarantees',
        'physical_bindings':dict(sorted(bindings.items()))}
    value['source_bindings']=source_bindings
    value['context_hash']=_hash(value)
    return value
