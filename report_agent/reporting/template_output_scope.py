"""Explicit administrator-selected template requirements; never U9 mapping proof."""
from .business_scope import inspect_business_scope
from report_agent.ingestion.finereport_xml import parse_finereport_xml


def validate_template_output_scope(raw, dataset, selection, source_columns=None):
    if (not isinstance(selection, dict) or set(selection) != {'kind','required_fields','excluded_hidden_fields'}
            or selection['kind'] != 'template_used_business_fields_v1'):
        raise ValueError('Explicit closed template output scope required')
    required=selection['required_fields'];excluded=selection['excluded_hidden_fields']
    if (not isinstance(required,list) or not required or
            any(not isinstance(x,str) or not x for x in required) or
            len({x.casefold() for x in required}) != len(required) or not isinstance(excluded,list)):
        raise ValueError('Unique nonempty template requirements required')
    scope=inspect_business_scope(raw);fields=scope['fields'].get(dataset,[])
    if scope['unresolved']:
        raise ValueError('Unresolved dynamic or script dependencies require investigation before template scope selection')
    expected={x.casefold() for x in fields};removed=set()
    root=parse_finereport_xml(raw)
    reports=list(root.findall('.//Report'))
    for row in excluded:
        if (not isinstance(row,dict) or set(row)!={'field','reason'} or
                not isinstance(row['field'],str) or not isinstance(row['reason'],str) or not row['reason'].strip()):
            raise ValueError('Explicit administrator exclusion rationale required')
        field=row['field'];key=field.casefold()
        bindings=[b for b in scope['bindings'] if b['dataset']==dataset and b['field'].casefold()==key]
        if (key in removed or not bindings or scope['unresolved'] or
                any(b['kind']!='conservative_hidden_dependency' or b.get('referenced_by_formula') is not False for b in bindings)):
            raise ValueError('Visible, referenced or unresolved dependencies cannot be excluded')
        for binding in bindings:
            matching=[]
            for report in reports:
                if report.get('name','') != binding['sheet']:continue
                matching += [c for c in report.findall('./CellElementList/C')
                             if c.get('c')==str(binding['column']) and c.get('r')==str(binding['row'])]
            if len(matching)!=1 or matching[0].find('Expand') is None or matching[0].find('Expand').get('dir')!='0':
                raise ValueError('Nonexpanding original hidden binding proof required')
        removed.add(key)
    wanted={x.casefold() for x in required}
    if wanted != expected-removed:
        raise ValueError('Complete template dependency closure required')
    if source_columns is not None and not wanted <= {x.casefold() for x in source_columns}:
        raise ValueError('Required template fields are absent from measured source output')
    return {'kind':selection['kind'],'required_fields':list(required),
            'excluded_hidden_fields':list(excluded),'source_inventory_fields':list(fields),
            'administrator_scope_selection':True,'business_equivalence_verified':False,
            'source_output_interface_verified':source_columns is not None,
            'native_render_verified':False}


def required_output_columns(contract):
    conditional=contract.get('conditional_output_requirements')
    if conditional is not None:
        if (contract.get('requirements_only') is not True or contract.get('verified') is not False or contract.get('columns')!=[]
                or 'template_output_scope' in contract or conditional.get('kind')!='source_declared_interface_v1'
                or conditional.get('administrator_requirements_validated') is not True
                or any(conditional.get(flag) is not False for flag in ['source_output_interface_verified',
                    'source_output_types_verified','source_execution_verified','business_equivalence_verified',
                    'source_program_execution_authorized','business_approved'])):
            raise ValueError('Validated conditional source requirements must remain unverified and execution unauthorized')
        fields=conditional.get('required_fields')
        if (not isinstance(fields,list) or not fields or any(not isinstance(f,str) or not f for f in fields)
                or len({f.casefold() for f in fields})!=len(fields)):
            raise ValueError('Complete unique conditional source requirements required')
        return list(fields)
    scope=contract.get('template_output_scope')
    if scope is not None:
        if scope.get('kind')!='template_used_business_fields_v1' or scope.get('administrator_scope_selection') is not True:
            raise ValueError('Validated administrator template scope required')
        fields=scope.get('required_fields')
        if not isinstance(fields,list) or not fields or (not contract.get('requirements_only') and
                not set(x.casefold() for x in fields)<=set(x.casefold() for x in contract['columns'])):
            raise ValueError('Template scope conflicts with full source metadata')
        return fields
    return contract['columns']
