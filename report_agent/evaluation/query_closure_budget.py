"""Finite complete-field closure for the actual registered query resources."""

def audit_query_closure_budget(resources, resource_names, policy):
    if policy is None:
        policy={'table_budget':20,'max_schema_records':5000}
    if not isinstance(policy, dict) or set(policy) != {'table_budget', 'max_schema_records'}:
        raise ValueError('Explicit query closure budgets required')
    tables=policy['table_budget']; columns=policy['max_schema_records']
    if type(tables) is not int or not 1<=tables<=20 or type(columns) is not int or not 1<=columns<=5000:
        raise ValueError('Query closure budgets cannot exceed 20 tables or 5000 records')
    wanted={tuple(str(v).casefold() for v in n) for n in resource_names}
    selected=[r for r in resources if tuple(r[k].casefold() for k in ['database','schema','table']) in wanted]
    if len(selected)!=len(wanted):
        raise ValueError('Actual query resource closure incomplete or duplicated')
    count=sum(len(r['columns']) for r in selected)
    if len(selected)>tables or count>columns:
        raise ValueError('Actual query complete-field closure exceeds budget')
    return {'tables':len(selected),'schema_records':count,'table_budget':tables,
            'max_schema_records':columns,'complete_registered_interfaces':True}
