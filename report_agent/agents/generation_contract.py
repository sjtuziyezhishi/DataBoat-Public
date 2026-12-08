"""Shared model-output boundaries; no semantic answer repair or DB access."""
from dataclasses import asdict
import json
from pathlib import Path
from uuid import uuid4


CONTRACT_GUIDANCE = '''
Follow context.generation_contract when supplied. Runtime parameters are part of
the reusable report interface: reference every required_sql_parameters entry as an
unquoted T-SQL @name token in the appropriate calculation/filter. Do not replace
parameters with literals, GETDATE(), comments, quoted text or mere output aliases.
Keep optional empty-value filter semantics from the original SQL; do not add dummy
parameter uses only to satisfy validation. Every emitted identifier hypothesis and
decision claim must cite at least one supplied evidence reference. Do not invent
references or add claims without evidence. For a RepairInput, preserve the original
task and correct the exact validation_error path within the same repair budget.
An evidence pack/report identifier or hash identifies a container, not a factual
schema citation. For hypotheses use the existing physical_reference_field and
only explicitly allowed supporting IDs; do not cite an observation merely because
its text is visible. Preserve the original SUM null semantics: do not erase known
subtotals by making an entire group NULL when one member is unknown, unless the
source or verified business rule requires that. All-NULL sums remain NULL; never
invent zeros or label a known partial subtotal complete. Preserve original grouping
keys and full date precision, not just displayed aging days. Return exactly the
source report fields; diagnostics belong in assumptions or Manager sidecars.
The template_output_aliases name fields actually referenced by the original CPT.
When required_source_output_aliases is nonempty, it is the full required SQL
output interface: return every listed alias, not only the template subset. The
template subset does not override or shrink this interface. A field name contract
does not establish its U9 mapping: do not invent NULL/zero values merely to pass
validation. If evidence is insufficient, identify the missing mappings explicitly.
Retain those aliases and use verified U9 paths where available; identify unresolved
mappings explicitly. These bindings are report requirements, not a complete source
SQL interface, database schema proof, or physical U9 evidence. Do not invent values
or discard known working fields merely because another binding remains unresolved.
When evidence is missing or a relationship/status/predicate is assumed, preserve
that exact unresolved condition in decision_trace warning/error claims, candidate
assumptions or review notes with the supplied references. An empty SQL string is
not a substitute for these substantive diagnostics. Describe needed catalogue,
relationship or scoped measurement evidence without inventing a mapping or value.
The administrator may run a finite source-only evidence preparation revision; the
model may request an investigation but cannot grant access, widen its budget or
certify a business definition.
'''.strip()


def generation_contract(context):
    source = context.get('source_contract') or {}
    names = source.get('parameters', ())
    if not names:
        names = (context.get('evidence') or {}).get('source_parameters', ())
    evidence = context.get('evidence') or {}
    if 'allowed_schema_refs' in evidence:
        schema_field = 'allowed_schema_refs'
    elif evidence.get('preparation_mode') == 'expert':
        schema_field = 'selected_schema_refs'
    else:
        schema_field = 'candidate_schema_refs'
    from report_agent.execution.shared_validation import validated_supporting_refs
    supporting = sorted(validated_supporting_refs(evidence.get('runtime_observations'), evidence.get(schema_field, ())))
    from report_agent.agents.static_context import static_module_supporting_refs
    supporting = sorted(set(supporting) | static_module_supporting_refs(evidence))
    bindings = evidence.get('source_template_field_bindings') or context.get('source_template_field_bindings') or {}
    aliases = []; seen = set()
    for entry in bindings.get('fields', ()):
        name = entry.get('column_name')
        if isinstance(name, str) and name and name.casefold() not in seen:
            seen.add(name.casefold()); aliases.append(name)
    return {
        'row_budget_scope': context.get('row_budget_scope', {'mode':'bounded_query_v1','max_rows':context.get('max_rows')}),
        'required_source_output_aliases': list(evidence.get('source_output_columns') or context.get('source_output_columns') or []),
        'source_output_scope': 'full supplied source output interface; not proof of U9 mappings or business values',
        'template_output_aliases': aliases,
        'template_binding_scope': 'source CPT structured references; not a complete source SQL or verified U9 mapping',
        'required_sql_parameters': ['@' + name for name in names],
        'parameter_rule': 'Use unquoted @name T-SQL tokens in meaningful source-equivalent calculations/filters; preserve empty-value filter semantics.',
        'citation_rule': 'Each hypothesis needs nonempty refs from the existing physical reference list or explicitly allowed supporting IDs. Static-source fact IDs supplement physical citations only; they are not executed measurements, output provenance or identifier authority. A pack/report ID or hash is not a factual citation. Decision trace refs follow their own stage provenance rules.',
        'physical_reference_field': 'context.evidence.' + schema_field,
        'allowed_hypothesis_supporting_refs': supporting,
    }


def validate_collection_constraints(value, schema, path='$'):
    """Check declared cardinality with paths; domain decoders enforce the rest."""
    if isinstance(value, dict):
        for key, child in schema.get('properties', {}).items():
            if key in value:
                validate_collection_constraints(value[key], child, path + '.' + key)
    elif isinstance(value, list):
        if len(value) < schema.get('minItems', 0):
            raise ValueError(f'{path}: requires at least {schema["minItems"]} item(s)')
        for i, item in enumerate(value):
            validate_collection_constraints(item, schema.get('items', {}), f'{path}[{i}]')


def record_attempt(client, stage, result, status, error=''):
    """Private structured output + usage for this invocation, never model CoT."""
    directory = getattr(getattr(client, 'config', None), 'audit_directory', None)
    if directory is None:
        return
    directory = Path(directory) / 'attempts'
    directory.mkdir(parents=True, exist_ok=True)
    from report_agent.evidence.generation_gaps import generation_gap, validator_failure
    gap = generation_gap(output=result.data)
    value = {'stage': stage, 'status': status, 'validation_error': error,
             'usage': asdict(result.usage), 'thread_id': result.thread_id,
             'structured_output': result.data, 'validator_failure': validator_failure(error)}
    if gap['conditions']: value['gap_decision'] = gap
    with (directory / (uuid4().hex + '.json')).open('x', encoding='utf-8') as handle:
        json.dump(value, handle, ensure_ascii=False, sort_keys=True)
