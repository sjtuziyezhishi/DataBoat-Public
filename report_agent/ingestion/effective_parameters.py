"""Source-only parameter precedence for deterministic evaluator fixtures.

Explicit runtime values override report-level saved literals, which override the
selected dataset's saved literals. A dataset's defaults never supply values for
another dataset. This is not a FineReport expression/widget evaluator. Unknown
serialized objects, formulas and whitespace-framed objects require an explicit
runtime value instead of a guessed scalar.
"""
import hashlib
import json
import re
from .finereport_xml import parse_finereport_xml

_NAME = re.compile(r'[A-Za-z_][A-Za-z0-9_]{0,79}')


def _values(container):
    values = {}
    for parameter in container.findall('./Parameter') if container is not None else []:
        attrs = parameter.find('Attributes')
        name = parameter.get('name') or (attrs.get('name') if attrs is not None else None)
        if not isinstance(name, str) or not _NAME.fullmatch(name) or name in values:
            raise ValueError('Unique literal parameter names required')
        obj = parameter.find('O')
        supported = (obj is not None and len(obj) == 0 and set(obj.attrib) <= {'t'}
                     and obj.get('t', 'S') == 'S' and obj.text is not None
                     and obj.text == obj.text.strip())
        values[name] = {'state': 'literal' if supported else 'requires_runtime_value',
                        'value': obj.text if supported else None,
                        'raw_saved_text': obj.text if obj is not None else None}
    return values


def resolve_effective_parameters(raw, dataset, *, runtime_parameters=None):
    """Return exact effective values and source evidence, or fail unresolved.

    Only explicit WorkBook/Parameters is accepted as a shared saved-value
    container. ReportParameterAttr and widgets are not interpreted as values.
    Inputs are source metadata; this function executes no formula, SQL or model.
    """
    root = parse_finereport_xml(raw)
    nodes = [node for node in root.findall('./TableDataMap/TableData')
             if node.get('name') == dataset]
    if len(nodes) != 1:
        raise ValueError('Exactly one selected original dataset required')
    overrides = {} if runtime_parameters is None else dict(runtime_parameters)
    if any(not isinstance(k, str) or not _NAME.fullmatch(k)
           or not isinstance(v, (str, int, float, bool, type(None)))
           for k, v in overrides.items()):
        raise ValueError('Explicit scalar runtime parameters required')
    saved = _values(nodes[0].find('Parameters'))
    shared = _values(root.find('Parameters'))
    names = set(saved) | set(shared) | set(overrides)
    query = nodes[0].findtext('Query', '')
    names.update(re.findall(r'\$\{([A-Za-z_][A-Za-z0-9_]*)\}', query))
    values = {}; evidence = {}; unresolved = []
    for name in sorted(names):
        if name in overrides:
            values[name] = overrides[name]; evidence[name] = 'explicit_runtime'
            continue
        entry = shared.get(name, saved.get(name))
        if entry is None or entry['state'] != 'literal':
            unresolved.append(name); continue
        values[name] = entry['value']
        evidence[name] = 'report_saved_literal' if name in shared else 'dataset_saved_literal'
    canonical = json.dumps(values, ensure_ascii=False, sort_keys=True,
                           separators=(',', ':'), allow_nan=False).encode()
    return {'state': 'resolved' if not unresolved else 'requires_runtime_parameters',
            'dataset': dataset, 'parameters': values, 'parameter_sources': evidence,
            'unresolved': unresolved, 'dataset_saved_inventory': saved,
            'report_saved_inventory': shared,
            'source_cpt_sha256': hashlib.sha256(raw).hexdigest(),
            'parameters_sha256': hashlib.sha256(canonical).hexdigest(),
            'expressions_executed': False}
