"""Conservative template field inventory, separate from business validation.

Disabled cache configuration is not a cell dependency. Hidden cells can still
feed formulas. This module does not execute formulas, scripts, SQL or CPT hooks.
"""
import re

from report_agent.ingestion.finereport_xml import parse_finereport_xml


def compare_template_field_bindings(source_raw, target_raw):
    """Expose same-slot field changes for investigation, never infer equivalence.

    A renamed business field can be intentional. Conversely, a same-named view
    column can be unrelated. Layout hints must be followed through actual SQL.
    """
    source=inspect_business_scope(source_raw)
    target=inspect_business_scope(target_raw)

    def slots(inventory):
        grouped={};unplaced=[]
        for binding in inventory['bindings']:
            if 'row' not in binding or 'column' not in binding:
                unplaced.append(binding)
                continue
            key=(binding['sheet'],binding['row'],binding['column'])
            grouped.setdefault(key,[]).append(binding)
        return grouped,unplaced

    old,old_unplaced=slots(source);new,new_unplaced=slots(target)
    candidates=[]
    for sheet,row,column in sorted(set(old)&set(new)):
        key=(sheet,row,column)
        a=sorted({b['field'] for b in old[key]});b=sorted({b['field'] for b in new[key]})
        candidates.append({'sheet':sheet,'row':row,'column':column,
            'source_bindings':old[key],'target_bindings':new[key],
            'source_fields':a,'target_fields':b,'field_names_changed':a!=b,
            'basis':'same_template_slot_only_requires_sql_and_business_review'})
    return {'inspection_version':'template-slot-correspondence-v1',
        'correspondence_candidates':candidates,
        'unmatched_source_bindings':old_unplaced+[b for k,v in old.items() if k not in new for b in v],
        'unmatched_target_bindings':new_unplaced+[b for k,v in new.items() if k not in old for b in v],
        'source_unresolved':source['unresolved'],'target_unresolved':target['unresolved'],
        'business_equivalence_verified':False}


def inspect_business_scope(raw):
    root = parse_finereport_xml(raw)
    parents = {child: node for node in root.iter() for child in node}
    bindings, hidden, inactive, active, unresolved = [], [], set(), set(), set()
    coordinate_refs = set()

    def ancestors(node):
        while node in parents:
            node = parents[node]
            yield node

    def context(node):
        chain = [node, *ancestors(node)]
        return chain, next((n for n in chain if n.tag == 'C'), None), next((n for n in chain if n.tag == 'Report'), None)

    def visible_dimension(report, tag, index):
        node = report.find(tag)
        if node is None:
            return True
        try:
            values = [int(x.strip()) for x in (node.text or '').split(',') if x.strip()]
            return (values[index] if index < len(values) else int(node.get('defaultValue', '1'))) != 0
        except (ValueError, IndexError):
            unresolved.add('unresolved_dimensions')
            return True

    for node in root.iter():
        chain, cell, report = context(node)
        if any(n.tag == 'TableDataMap' for n in chain):
            continue
        if node.tag == 'StrategyConfig':
            name = node.get('dsName')
            if name:
                target = active if node.get('enabled', '').lower() == 'true' or node.get('activeInitiation', '').lower() == 'true' else inactive
                target.add(name)
            continue
        if any(n.tag == 'StrategyConfig' for n in chain):
            continue
        text = ''.join(node.itertext())
        is_formula = (node.tag in {'Formula', 'F'} or node.tag == 'O' and
                      (node.get('t') in {'F', 'Formula'} or
                       node.get('class', '').rsplit('.', 1)[-1] == 'Formula'))
        if is_formula:
            if re.search(r'\b(?:INDIRECT|OFFSET|EVAL)\s*\(', text, re.I):
                unresolved.add('dynamic_cell_reference')
            if re.search(r'\b[A-Z]+[1-9][0-9]*\s*:\s*[A-Z]+[1-9][0-9]*', text, re.I):
                unresolved.add('range_dependency_requires_review')
            if re.search(r'\b\w+\.(?:select|value|sum)\s*\(', text, re.I):
                unresolved.add('dataset_formula_reference_requires_review')
            for letters, row in re.findall(r'(?<![A-Za-z0-9_])\$?([A-Za-z]{1,3})\$?([1-9][0-9]*)\b', text):
                col = 0
                for char in letters.upper():
                    col = col * 26 + ord(char) - ord('A') + 1
                coordinate_refs.add((id(report), col - 1, int(row) - 1))
        if ('script' in node.tag.lower() or 'javascript' in node.get('class', '').lower()) and text.strip():
            unresolved.add('script_dependencies_require_review')
        name, field = node.get('dsName'), node.get('columnName')
        if not name or not field:
            continue
        record = {'dataset': name, 'field': field, 'sheet': report.get('name', '') if report is not None else '', 'kind': 'bound_field'}
        is_hidden = False
        if cell is not None and report is not None:
            try:
                c, r = int(cell.get('c')), int(cell.get('r'))
                if c < 0 or r < 0:
                    raise ValueError('virtual cell')
                record.update(column=c, row=r)
                is_hidden = not visible_dimension(report, 'ColumnWidth', c) or not visible_dimension(report, 'RowHeight', r)
                record['_coordinate'] = (id(report), c, r)
            except (ValueError, TypeError):
                unresolved.add('unresolved_cell_coordinates')
        if is_hidden:
            hidden.append(record)
        else:
            bindings.append(record)
        owner = next((n for n in chain if n.tag == 'O' and n.get('t') == 'DSColumn'), None)
        if owner is not None and node is owner.find('Attributes'):
            attr = owner.find('Attributes')
            if attr is not None and attr.get('dsName'):
                for condition in owner.findall('./Condition'):
                    for key in condition.findall('.//CNAME'):
                        value = ''.join(key.itertext()).strip()
                        if value:
                            record.setdefault('_lookup_keys', []).append({'dataset': attr.get('dsName'), 'field': value, 'sheet': record['sheet'], 'kind': 'lookup_key'})
    visible = {}
    for record in bindings:
        visible.setdefault(record['dataset'], set()).add(record['field'])
        for key in record.get('_lookup_keys', []):
            visible.setdefault(key['dataset'], set()).add(key['field'])
    for record in hidden:
        referenced = record.get('_coordinate') in coordinate_refs
        record['referenced_by_formula'] = referenced
        # Static zero dimensions are insufficient proof of irrelevance: print,
        # conditional visibility and custom cell features can consume these.
        bindings.append({**record, 'kind': 'hidden_dependency' if referenced else 'conservative_hidden_dependency'})
    fields = {}
    for record in list(bindings):
        bindings.extend(record.pop('_lookup_keys', []))
    for record in bindings:
        fields.setdefault(record['dataset'], set()).add(record['field'])
    for record in [*bindings, *hidden]:
        record.pop('_coordinate', None)
        record.pop('_lookup_keys', None)
    return {'scope': 'template_used_business_fields_v1', 'fields': {k: sorted(v) for k, v in sorted(fields.items())},
            'visible_fields': {k: sorted(v) for k, v in sorted(visible.items())},
            'bindings': bindings, 'hidden_bindings': hidden,
            'inactive_cache_datasets': sorted(inactive), 'active_cache_datasets': sorted(active),
            'unresolved': sorted(unresolved), 'business_equivalence_verified': False,
            'limitations': ['Static dependency inventory; formulas and scripts are not executed.',
                            'No dataset is proven unused merely by absence of a static field binding.']}
