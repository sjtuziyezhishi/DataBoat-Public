"""Compile confirmed detail columns using exact, captured view-column lineage.

No name-based business mapping and no new joins: the selected view's existing
row grain is preserved. Calculations/ambiguous sources require the planner.
"""
import hashlib
import re
import sqlglot
from sqlglot import exp
from sqlglot.optimizer.scope import build_scope
from .contracts import artifact_hash


def _ref(table,column):return 'schema:u9:column:'+table+'.'+column


def direct_lineage(rows):
    result={};seen={}
    for row in rows:
        definition=row.get('definition') or ''
        name='dbo.'+row['object_name'];key=name.casefold()
        digest=hashlib.sha256(definition.encode()).hexdigest()
        if key in seen and seen[key]!=digest:
            result.pop(key,None);seen[key]=None;continue
        if key in seen and seen[key] is None:continue
        seen[key]=digest
        if re.search(r'(?i)(password|pwd|user id|providerstring)\s*=',definition):continue
        try:
            tree=sqlglot.parse_one(definition,read='tsql')
            if not isinstance(tree,exp.Create) or str(tree.args.get('kind')).upper()!='VIEW':continue
            if not isinstance(tree.this,exp.Table) or ((tree.this.db or 'dbo')+'.'+tree.this.name).casefold()!=key:continue
            query=tree.expression
            if not isinstance(query,exp.Select):continue
            for _ in range(5):
                source=query.args.get('from_')
                if (len(query.expressions)!=1 or not isinstance(query.expressions[0],exp.Star)
                        or query.args.get('joins') or not source or not isinstance(source.this,exp.Subquery)
                        or not isinstance(source.this.this,exp.Select)):break
                query=source.this.this
            scope=build_scope(query)
            if scope is None:continue
            columns={}
            for projection in query.expressions:
                value=projection.this if isinstance(projection,exp.Alias) else projection
                if not isinstance(value,exp.Column) or not value.table:continue
                source=next((s for alias,s in scope.sources.items() if alias.casefold()==value.table.casefold()),None)
                if not isinstance(source,exp.Table) or source.catalog:continue
                physical=_ref((source.db or 'dbo')+'.'+source.name,value.name)
                label=projection.alias_or_name
                columns.setdefault(physical.casefold(),[]).append(label)
            result[key]={'table':name,'columns':columns,'definition_sha256':digest}
        except sqlglot.errors.SqlglotError:continue
    return result


def _type(value):
    value=value.lower().split('(')[0]
    if value in {'tinyint','smallint','int','bigint'}:return 'integer'
    if value in {'numeric','decimal','money','smallmoney','float','real'}:return 'decimal'
    if value=='date':return 'date'
    if value in {'datetime','datetime2','smalldatetime','datetimeoffset'}:return 'datetime'
    if value=='bit':return 'boolean'
    return 'text'


def projection_guidance_context(requirement,candidate):
    """Bind applicable notes and frozen knowledge without interpreting them.

    Match the generation-side selection_guidance scope: only accepted records
    whose physical ref is still selected can affect this deterministic shortcut.
    All original evidence remains on the candidate, including inactive records.
    Knowledge versions/content/context are semantic inputs; use receipts remain
    accounting records and do not cause an otherwise identical cache miss.
    """
    selected=candidate.get('selected_fields',{})
    guidance=[]
    for record in candidate.get('field_selection_evidence',[]):
        selection=record.get('selection',{})
        if (record.get('decision')!='accepted' or not isinstance(selection,dict)
                or selection.get('field_id') not in selected
                or selection.get('ref_id')!=selected[selection['field_id']]):continue
        guidance.append({'role':record.get('role'),'field_id':selection['field_id'],
            'ref_id':selection['ref_id'],'notes':record.get('notes','')})
    result={'requirement_sha256':artifact_hash(requirement),
        'guidance':requirement.get('guidance',[]),'unknowns':requirement.get('unknowns',[]),
        'selection_guidance':guidance,
        'knowledge':{'entries':candidate.get('knowledge_entries',[]),
            'conflicts':candidate.get('knowledge_conflicts',[]),
            'context':candidate.get('knowledge_context'),
            'retrieval_context':candidate.get('knowledge_retrieval_context'),
            'scope_bindings':candidate.get('knowledge_scope_bindings',{})}}
    if 'report_field_directives' in candidate:
        result['report_field_directives']=candidate['report_field_directives']
    # Keep legacy fingerprints byte-compatible when no business-definition
    # dependency exists. A scoped empty retrieval still binds its context and
    # snapshot so withdrawing a prior definition invalidates the old proof.
    if any(candidate.get(key) for key in ('business_knowledge','business_knowledge_context',
            'business_knowledge_conflicts','business_knowledge_snapshot_sha256')):
        result['business_knowledge']={'entries':candidate.get('business_knowledge',[]),
            'context':candidate.get('business_knowledge_context'),
            'conflicts':candidate.get('business_knowledge_conflicts',[]),
            'snapshot_sha256':candidate.get('business_knowledge_snapshot_sha256')}
    return result


def resolve_projection(requirement,candidate,runtime,definitions):
    """Return a deterministic exact-projection plan, or None without weakening gates."""
    selected=candidate.get('selected_fields',{})
    if set(selected)!={f['id'] for f in requirement['fields']}:return None
    # This shortcut preserves captured row/column lineage, but cannot interpret
    # a scoped mapping, predicate, formula or other approved business rule.
    # The existing planner receives the exact frozen entries and their scope.
    if (candidate.get('knowledge_entries') or candidate.get('knowledge_conflicts')
            or candidate.get('business_knowledge') or candidate.get('business_knowledge_conflicts')
            or candidate.get('report_field_directives')):return None
    if requirement.get('grain')!='明细记录' or requirement.get('metrics') or requirement.get('sorting'):return None
    scope=requirement.get('scope',{}).get('organization',{})
    if scope.get('state')!='confirmed' or set(p['name'] for p in requirement['parameters'])!={'org'}:return None
    if any(v.get('state')!='confirmed' for v in requirement['scope'].values()):return None
    # Additional scopes require real predicates; never silently drop them.
    if set(requirement['scope'])!={'organization'}:return None
    context=projection_guidance_context(requirement,candidate)
    notes=context['guidance']+context['unknowns']
    notes += [row['notes'] for row in context['selection_guidance']
              if not isinstance(row['notes'],str) or row['notes'].strip()]
    # Freeform accepted instructions may change date, organization or grain.
    # Keep the choices and defer to the existing planner rather than silently
    # compiling only the organization predicate or inventing a new filter.
    if any(not isinstance(note,str) or note.strip().casefold() not in {'demo','test','测试','演示'} for note in notes):return None
    lineage=direct_lineage(definitions)
    resources={('dbo.'+r['table']).casefold():r for r in runtime['resources'] if r['schema']=='dbo'}
    selected_tables={r.rsplit('.',1)[0].removeprefix('schema:u9:column:').casefold() for r in selected.values()}
    for table in sorted(selected_tables):
        resource=resources.get(table)
        if not resource:continue
        names={c['name'].casefold():c for c in resource['columns']}
        if 'orgcode' not in names:continue
        scope_bindings=[ref for ref,outputs in lineage.get(table,{}).get('columns',{}).items()
                        if len(outputs)==1 and outputs[0].casefold()==names['orgcode']['name'].casefold()]
        scope_lineage=None
        if len(scope_bindings)==1:
            scope_lineage={'source_ref':scope_bindings[0],'output_column':names['orgcode']['name'],
                           'view_table':resource['database']+'.'+resource['schema']+'.'+resource['table'],
                           'definition_sha256':lineage[table]['definition_sha256']}
        if 'orgname' not in names and not scope_lineage:continue
        bindings={_ref(resource['schema']+'.'+resource['table'],c['name']).casefold():('s',c['name'],_ref(resource['schema']+'.'+resource['table'],c['name'])) for c in resource['columns']}
        for physical,outputs in lineage.get(table,{}).get('columns',{}).items():
            if len(outputs)==1 and outputs[0].casefold() in names:
                output=names[outputs[0].casefold()]['name'];bindings[physical]=('s',output,_ref(resource['schema']+'.'+resource['table'],output))
        joins=[];join_keys=[]
        from report_agent.portal.relations import extract_relations
        facts=extract_relations([r for r in definitions if ('dbo.'+r['object_name']).casefold()==table])
        # Resolve only evidenced many-to-one ID links. Runtime probes independently
        # check RHS uniqueness before any sample can use these joins.
        needed={ref.rsplit('.',1)[0].removeprefix('schema:u9:column:').casefold() for ref in selected.values() if ref.casefold() not in bindings}
        for _ in range(len(needed)):
            progress=False
            for target in sorted(needed):
                r=resources.get(target)
                if not r:continue
                edges=[]
                exposed_id=bindings.get(_ref(r['schema']+'.'+r['table'],'ID').casefold())
                if exposed_id:edges.append((exposed_id,'ID',lineage.get(table,{}).get('definition_sha256')))
                for e in facts['edges']:
                    for lt,lc,rt,rc in [(e['left_table'],e['left_column'],e['right_table'],e['right_column']),(e['right_table'],e['right_column'],e['left_table'],e['left_column'])]:
                        left=bindings.get(_ref(lt,lc).casefold())
                        if left and rt.casefold()==target and rc.casefold()=='id':edges.append((left,rc,e['source_sha256']))
                if not edges:continue
                unique={(a,b,c) for a,b,c in edges}
                if len(unique)!=1:continue
                (left,rc,digest),=unique;alias='j'+str(len(joins)+1)
                if not any(col['name'].casefold()==rc.casefold() for col in r['columns']):continue
                physical='.'.join('['+r[k].replace(']',']]')+']' for k in ('database','schema','table'))
                # Constants and additional ON conditions are not inferred away:
                # ID lookup only, preserving the existing selected view row set.
                joins.append({'kind':'LEFT','table':physical,'alias':alias,'on':left[0]+'.['+left[1]+'] = '+alias+'.['+rc+']'})
                join_keys.append({'table':r['database']+'.'+r['schema']+'.'+r['table'],'column':rc,'alias':alias,'definition_sha256':digest})
                for col in r['columns']:
                    ref=_ref(r['schema']+'.'+r['table'],col['name']);bindings.setdefault(ref.casefold(),(alias,col['name'],ref))
                needed.remove(target);progress=True;break
            if not progress:break
        resolved={};projections=[];proof=[]
        for field in requirement['fields']:
            ref=selected[field['id']];owner,column=ref.removeprefix('schema:u9:column:').rsplit('.',1)
            binding=bindings.get(ref.casefold())
            if not binding:break
            alias,name,effective=binding
            actual_owner,actual_name=effective.removeprefix('schema:u9:column:').rsplit('.',1)
            actual=resources[actual_owner.casefold()];c=next(col for col in actual['columns'] if col['name'].casefold()==actual_name.casefold())
            resolved[field['id']]=effective
            projections.append({'field_id':field['id'],'expression':alias+'.['+name.replace(']',']]')+']','type':_type(c['type'])})
            proof.append({'field_id':field['id'],'selected_ref':ref,'execution_ref':effective,
                          'definition_sha256':lineage.get(table,{}).get('definition_sha256') if effective.casefold()!=ref.casefold() else None})
        if len(resolved)!=len(selected):continue
        physical='.'.join('['+resource[k].replace(']',']]')+']' for k in ('database','schema','table'))
        # Use an exposed, definition-proven source row ID for stable bounded
        # reading. No field, predicate, multiplicity or aggregation is changed.
        row_ids=sorted({outputs[0] for ref,outputs in lineage.get(table,{}).get('columns',{}).items()
            if ref.endswith('.id') and len(outputs)==1 and outputs[0].casefold() in names
            and outputs[0].casefold().endswith(('lineid','line_id'))},key=str.casefold)
        order=['s.['+row_ids[0].replace(']',']]')+']'] if row_ids else []
        return {'plan':{'projections':projections,'source':{'table':physical,'alias':'s'},'joins':joins,
            'predicates':['s.['+names['orgcode']['name']+'] = @org'],'group_by':[],'order_by':order,
            'distinct':False,'business_top':None,'pending':[]},'resolved_fields':resolved,
            'evidence':{'kind':'confirmed_selection_direct_lineage_v1','fields':proof,
                        'grain':'existing_source_rows_preserved','new_joins':bool(joins),'join_keys':join_keys,'scope_lineage':scope_lineage,'default_read_order':order,'business_approval':False}}
    return None
