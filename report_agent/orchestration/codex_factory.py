"""Wire Codex-backed stage agents into controlled architecture variants A/B/C."""

from __future__ import annotations

from report_agent.execution.shared_validation import validate_evidenced_read_only_sql, validate_output_evidence, validated_supporting_refs, VALIDATION_CONTRACT
from report_agent.execution.report_query_scope import report_scope_contract

from dataclasses import dataclass
import re
from typing import Any, Mapping

from report_agent.agents.codex_stage import CodexStageAgent, RepairInput, RetryingStageAgent
from report_agent.agents.codecs import (
    MONOLITHIC_PROPOSAL_CODEC,
    QUERY_PLAN_CODEC,
    REPORT_SPEC_CODEC,
    REVIEW_EVIDENCE_CODEC,
    SQL_CANDIDATE_CODEC,
    SUPERVISOR_DECISION_CODEC,
)
from report_agent.agents.prompts import (
    MONOLITHIC_PROMPT,
    PLANNER_PROMPT,
    REQUIREMENT_PROMPT,
    REVIEWER_PROMPT,
    SUPERVISOR_PROMPT,
    WORKER_PROMPT,
)
from report_agent.domain.artifacts import DecisionClaim, DecisionTrace, ReportSpec
from report_agent.domain.validation import require_text
from report_agent.evidence.models import EvidencePack
from report_agent.evidence.views import evidence_view
from report_agent.execution.safety import (
    validate_read_only_sql,
    validate_sql_identifiers,
    validate_substantive_report_sql,
)
from report_agent.execution.tsql_ast import validate_tsql_ast_with_timeout
from report_agent.orchestration.variants import (
    ArchitectureVariant,
    MonolithicCRunner,
    PipelineARunner,
    ReviewInput,
    SupervisorBRunner,
    WorkerInput,
)


_OUTPUT_IDENTIFIER = r"(?:\[(?:[^\]]|\]\])+\]|[^\W\d][\w$#]*)"
_IDENTIFIER_TOKEN = re.compile(_OUTPUT_IDENTIFIER)


def _outer_projection_segments(sql: str) -> tuple[str, ...]:
    """Split the outer SELECT list without parsing vendor-specific inner SQL."""
    depth = 0
    quote = None
    bracket = False
    select_end = None
    from_start = None
    index = 0
    while index < len(sql):
        char = sql[index]
        if quote:
            if char == quote and index + 1 < len(sql) and sql[index + 1] == quote:
                index += 2
                continue
            if char == quote:
                quote = None
            index += 1
            continue
        if bracket:
            if char == "]" and index + 1 < len(sql) and sql[index + 1] == "]":
                index += 2
                continue
            if char == "]":
                bracket = False
            index += 1
            continue
        if char in {"'", '"'}:
            quote = char
            index += 1
            continue
        if char == "[":
            bracket = True
            index += 1
            continue
        if char == "(":
            depth += 1
        elif char == ")":
            depth = max(0, depth - 1)
        elif depth == 0 and (char.isalpha() or char == "_"):
            end = index + 1
            while end < len(sql) and (sql[end].isalnum() or sql[end] in "_$#"):
                end += 1
            word = sql[index:end].casefold()
            if select_end is None and word == "select":
                select_end = end
            elif select_end is not None and word == "from":
                from_start = index
                break
            index = end
            continue
        index += 1
    if select_end is None or from_start is None:
        raise ValueError("unable to derive outer SELECT output contract")
    projection = sql[select_end:from_start].strip()
    projection = re.sub(r"^TOP\s*(?:\(\s*\d+\s*\)|\d+)\s+", "", projection,
                        flags=re.IGNORECASE)
    parts = []
    start = 0
    depth = 0
    quote = None
    bracket = False
    skip_next = False
    for index, char in enumerate(projection):
        if skip_next:
            skip_next = False
            continue
        if quote:
            if char == quote:
                if index + 1 < len(projection) and projection[index + 1] == quote:
                    skip_next = True
                else:
                    quote = None
            continue
        if bracket:
            if char == "]":
                if index + 1 < len(projection) and projection[index + 1] == "]":
                    skip_next = True
                else:
                    bracket = False
            continue
        if char in {"'", '"'}:
            quote = char
        elif char == "[":
            bracket = True
        elif char == "(":
            depth += 1
        elif char == ")":
            depth = max(0, depth - 1)
        elif char == "," and depth == 0:
            parts.append(projection[start:index].strip())
            start = index + 1
    parts.append(projection[start:].strip())
    return tuple(part for part in parts if part)


def _projection_name(expression: str, *, preserve_case: bool = False) -> str | None:
    def output_name(value):
        if value.startswith('"') and value.endswith('"'):
            name = value[1:-1].replace('""', '"')
            return name if preserve_case else name.casefold()
        name = value[1:-1].replace(']]', ']') if value.startswith('[') and value.endswith(']') else value
        return name if preserve_case else name.casefold()
    # Assignment aliases are a T-SQL projection form, not a missing output.
    # Keep quoted alias matching local to projection discovery: physical-name
    # evidence validation uses its own identifier grammar.
    alias_identifier = rf'(?:{_OUTPUT_IDENTIFIER}|"(?:[^"]|"")+")'
    assignment = re.match(rf'^\s*({alias_identifier})\s*=(?!=)\s*\S', expression)
    if assignment is not None:
        return output_name(assignment.group(1))
    # T-SQL allows a string literal immediately followed by its output alias.
    # Match the complete literal (including escaped quotes) so its contents
    # cannot be mistaken for a field name.
    literal_alias = re.fullmatch(
        rf"\s*N?'(?:[^']|'')*'\s*({alias_identifier})\s*",
        expression, re.IGNORECASE,
    )
    if literal_alias is not None:
        return output_name(literal_alias.group(1))
    match = re.search(rf"\bAS\s+({alias_identifier})\s*$",
                      expression, re.IGNORECASE)
    if match is None:
        match = re.search(
            rf'(?:\)|\]|"|[\w$#])\s+({alias_identifier})\s*$',
            expression,
        )
    if match is None:
        match = re.search(rf"\)({_OUTPUT_IDENTIFIER})\s*$", expression)
    if match is not None:
        return output_name(match.group(1))
    direct = re.fullmatch(
        rf"{alias_identifier}(?:\s*\.\s*{alias_identifier})*",
        expression.strip(),
    )
    if direct:
        return output_name(re.findall(alias_identifier, expression)[-1])
    return None


def _outer_from_subquery(sql: str) -> str | None:
    depth = 0
    quote = None
    bracket = False
    index = 0
    from_end = None
    while index < len(sql):
        char = sql[index]
        if quote:
            if char == quote and index + 1 < len(sql) and sql[index + 1] == quote:
                index += 2
                continue
            if char == quote:
                quote = None
            index += 1
            continue
        if bracket:
            if char == "]" and index + 1 < len(sql) and sql[index + 1] == "]":
                index += 2
                continue
            if char == "]":
                bracket = False
            index += 1
            continue
        if char in {"'", '"'}:
            quote = char
        elif char == "[":
            bracket = True
        elif char == "(":
            depth += 1
        elif char == ")":
            depth = max(0, depth - 1)
        elif depth == 0 and (char.isalpha() or char == "_"):
            end = index + 1
            while end < len(sql) and (sql[end].isalnum() or sql[end] in "_$#"):
                end += 1
            if sql[index:end].casefold() == "from":
                from_end = end
                break
            index = end
            continue
        index += 1
    if from_end is None:
        return None
    index = from_end
    while index < len(sql) and sql[index].isspace():
        index += 1
    if index >= len(sql) or sql[index] != "(":
        return None
    start = index + 1
    depth = 1
    quote = None
    bracket = False
    index += 1
    while index < len(sql):
        char = sql[index]
        if quote:
            if char == quote and index + 1 < len(sql) and sql[index + 1] == quote:
                index += 2
                continue
            if char == quote:
                quote = None
        elif bracket:
            if char == "]" and index + 1 < len(sql) and sql[index + 1] == "]":
                index += 2
                continue
            if char == "]":
                bracket = False
        elif char in {"'", '"'}:
            quote = char
        elif char == "[":
            bracket = True
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                return sql[start:index]
        index += 1
    return None


def _without_sql_comments(sql: str) -> str:
    """Ignore commented queries without altering literals or bracketed identifiers."""
    output = []
    index = 0
    quote = None
    while index < len(sql):
        char = sql[index]
        if quote:
            output.append(char)
            if char == quote:
                if index + 1 < len(sql) and sql[index + 1] == quote:
                    output.append(quote)
                    index += 2
                    continue
                quote = None
            index += 1
            continue
        if char in ("'", '"', '['):
            quote = ']' if char == '[' else char
        elif sql.startswith('--', index):
            end = sql.find('\n', index + 2)
            index = len(sql) if end < 0 else end
            output.append(' ')
            continue
        elif sql.startswith('/*', index):
            depth = 1
            index += 2
            while index < len(sql) and depth:
                if sql.startswith('/*', index):
                    depth += 1
                    index += 2
                elif sql.startswith('*/', index):
                    depth -= 1
                    index += 2
                else:
                    index += 1
            if depth:
                raise ValueError('unterminated source SQL comment')
            output.append(' ')
            continue
        output.append(char)
        index += 1
    return ''.join(output)


def _expand_output_star(sql: str, expression: str, *, preserve_case: bool = False,
                        _cte_scope=None, _active_ctes=()) -> tuple[str, ...]:
    """Expand the named outer relation, or every joined relation for bare star."""
    import sqlglot
    from sqlglot import exp
    def filter_template(match):
        macro = match.group(1)
        # Only optional predicates are ignored for interface discovery, never executed.
        if (macro.lstrip().casefold().startswith('if(')
                and re.search(r"['\"]\s+(?:and|or)\b", macro, re.IGNORECASE)
                and not re.search(r'\b(?:select|from|join|union|apply)\b', macro, re.IGNORECASE)):
            return ''
        if re.fullmatch(r'[A-Za-z_]\w*', macro):
            return '@' + macro
        raise ValueError('unable to resolve source SELECT star with structural template')
    parse_sql = re.sub(r'\$\{([^}]+)\}', filter_template, sql)
    # FineReport connection tokens can occur in scalar lookups. Make the token
    # syntactically opaque for output discovery only; never resolve its database.
    parse_sql = re.sub(r'\[([^\]]+)\]([A-Za-z_]\w*)(?=\s*\.)',
                       lambda m: '[' + m.group(1) + m.group(2) + ']', parse_sql)
    try:
        tree = sqlglot.parse_one(parse_sql, read='tsql')
    except sqlglot.errors.ParseError as exc:
        raise ValueError('unable to resolve source SELECT star output contract') from exc
    if not isinstance(tree, exp.Select):
        raise ValueError('unable to resolve source SELECT star output contract')
    origin = tree.args.get('from_')
    relations = ([origin.this] if origin is not None else []) + [j.this for j in tree.args.get('joins', ())]
    qualifier = expression.strip()[:-2].strip().strip('[]"').casefold() if expression.strip() != '*' else None
    if qualifier is not None:
        relations = [r for r in relations if r.alias_or_name.casefold() == qualifier]
    if not relations:
        raise ValueError('unable to resolve source SELECT star relation')
    ctes = dict(_cte_scope or {})
    ctes.update({c.alias.casefold(): c for c in (tree.args.get('with_').expressions if tree.args.get('with_') else ())})
    names = []
    for relation in relations:
        alias = relation.args.get('alias')
        columns = alias.args.get('columns') if alias else None
        if columns:
            names.extend(c.name if preserve_case else c.name.casefold() for c in columns)
        elif isinstance(relation, exp.Subquery):
            names.extend(_output_columns(relation.this.sql(dialect='tsql'),preserve_case=preserve_case,
                                         _cte_scope=ctes, _active_ctes=_active_ctes))
        elif (isinstance(relation, exp.Table) and not relation.db and not relation.catalog
              and relation.name.casefold() in ctes):
            cte = ctes[relation.name.casefold()]
            if id(cte) in _active_ctes:
                raise ValueError('unable to expand cyclic source SELECT star')
            columns = cte.args['alias'].args.get('columns')
            if columns:
                names.extend(c.name if preserve_case else c.name.casefold() for c in columns)
            else:
                names.extend(_output_columns(cte.this.sql(dialect='tsql'),preserve_case=preserve_case,
                    _cte_scope=ctes, _active_ctes=(*_active_ctes, id(cte))))
        else:
            raise ValueError('unable to expand physical source SELECT star without source schema')
    return tuple(names)


def _output_columns(sql: str, *, preserve_case: bool = False,
                    _cte_scope=None, _active_ctes=()) -> tuple[str, ...]:
    sql = _without_sql_comments(sql)
    names = []
    for item in _outer_projection_segments(sql):
        if item.strip() == "*" or item.strip().endswith(".*"):
            names.extend(_expand_output_star(sql, item,preserve_case=preserve_case,
                                            _cte_scope=_cte_scope, _active_ctes=_active_ctes))
        else:
            name = _projection_name(item,preserve_case=preserve_case)
            if name is not None:
                names.append(name)
    return tuple(dict.fromkeys(names))


def _validate_output_contract(source_sql: str, candidate_sql: str, *, source_columns=None) -> None:
    if source_columns is not None and (not source_columns or any(not isinstance(c,str) or not c for c in source_columns) or len(set(source_columns))!=len(source_columns)):
        raise ValueError('Invalid independently verified source projection')
    required = {c.casefold() for c in source_columns} if source_columns is not None else set(_output_columns(source_sql))
    actual = set(_output_columns(candidate_sql))
    missing = sorted(required - actual)
    if missing:
        raise ValueError("missing source output columns: " + ", ".join(missing))
    unexpected = sorted(actual - required)
    if unexpected:
        raise ValueError("unexpected source output columns: " + ", ".join(unexpected))


def _validate_parameter_contract(source_parameters, candidate_sql: str) -> None:
    from report_agent.execution.parameter_semantics import validate_runtime_parameters
    validate_runtime_parameters(candidate_sql, source_parameters)


def _normalized_identifier(value: str) -> tuple[str, ...]:
    return tuple(
        (token[1:-1] if token.startswith("[") else token).casefold()
        for token in _IDENTIFIER_TOKEN.findall(value)
    )


@dataclass(frozen=True)
class CodexAgentContext:
    report_id: str
    source_mode: str
    target_system: str
    source_report_id: str = ""
    evidence: Mapping[str, Any] | None = None
    evidence_pack: EvidencePack | None = None
    private_source: Mapping[str, Any] | None = None
    max_rows: int = 1000
    retry_budget: int = 1
    human_guides: tuple[Mapping[str, Any], ...] = ()
    feedback_resolution_file: str | None = None
    query_scope_mode: str = "bounded_query_v1"

    def __post_init__(self) -> None:
        require_text(self.report_id, "report_id")
        require_text(self.source_mode, "source_mode")
        require_text(self.target_system, "target_system")
        object.__setattr__(self, "evidence", dict(self.evidence or {}))
        object.__setattr__(self, "private_source", dict(self.private_source or {}))
        from report_agent.execution.report_query_scope import check_scope_mode
        check_scope_mode(self.query_scope_mode)
        if self.max_rows <= 0:
            raise ValueError("max_rows must be positive")
        if self.retry_budget < 0:
            raise ValueError("retry_budget must be non-negative")

    def to_dict(self, stage: str | None = None) -> dict[str, Any]:
        guides=list(self.human_guides)
        if self.feedback_resolution_file and stage in {'data_expert','planner','worker','monolithic','requirement'}:
            from report_agent.review.feedback_workset import load_guides
            loaded=load_guides(self.feedback_resolution_file)
            if any(g['report_id']!=self.report_id for g in loaded):raise ValueError('Feedback workset report mismatch')
            guides.extend(loaded)
        role_evidence = dict(self.evidence or {})
        static_modules = role_evidence.pop('static_module_evidence', None)
        module_catalog = role_evidence.get('record_catalog', {})
        original_module_refs = tuple(self.evidence_pack.candidate_schema_refs
            if self.evidence_pack is not None else module_catalog)
        observations = role_evidence.pop('runtime_observations', None)
        source_semantics = role_evidence.pop('source_semantic_context', None)
        if self.evidence_pack is not None:
            if stage is None:
                raise ValueError("stage is required for role-isolated evidence")
            catalog = role_evidence.pop("record_catalog", {})
            role_evidence.update(evidence_view(self.evidence_pack, stage))
            if catalog and stage not in {"requirement", "supervisor"}:
                refs = (
                    self.evidence_pack.selected_schema_refs
                    if self.evidence_pack.preparation_mode == "expert"
                    else self.evidence_pack.candidate_schema_refs
                )
                role_evidence["schema_records"] = [
                    catalog[ref] for ref in refs if ref in catalog
                ]
        if observations and stage not in {'requirement', 'supervisor'}:
            from report_agent.execution.shared_validation import validated_supporting_refs
            if self.evidence_pack is not None:
                allowed = set(self.evidence_pack.selected_schema_refs
                              if self.evidence_pack.preparation_mode == 'expert'
                              else self.evidence_pack.candidate_schema_refs)
            else:
                allowed = set(role_evidence.get('record_catalog', {}))
                allowed.update(row['ref_id'] for row in role_evidence.get('schema_records', ())
                               if isinstance(row, dict) and 'ref_id' in row)
            verified = (validated_supporting_refs(observations, allowed)
                        if observations.get('source_catalog_hash') and observations.get('source_bundle_hash')
                        else set())
            observations = {**observations, 'observations': [
                item for item in observations.get('observations', ())
                if item.get('observation_id') in verified]}
            role_evidence['runtime_observations'] = observations
        if self.private_source and stage == "requirement":
            # Original report semantics are input requirements, not U9 generation evidence.
            for key in ("dataset_id", "dataset_name", "source_report_name", "source_scope_contract", "source_sql", "source_sql_sha256",
                        "source_parameters", "source_table_refs", "source_original_sql_sha256",
                        "source_declared_parameters", "source_normalization_proof", "source_parameter_usage_proof", "source_template_notes", "source_template_field_bindings", "source_connection", "source_related_queries", "source_output_columns", "source_output_contract"):
                if key in self.private_source:
                    role_evidence[key] = self.private_source[key]
        elif self.private_source and stage != "supervisor":
            role_evidence.update(self.private_source)
        if self.private_source and stage != "supervisor":
            source_sql = self.private_source.get('source_sql')
            if source_sql:
                try:
                    verified=self.private_source.get('source_output_contract',{})
                    from report_agent.reporting.template_output_scope import required_output_columns
                    role_evidence['source_output_columns'] = list(required_output_columns(verified) if verified.get('verified') is True or verified.get('requirements_only') is True else _output_columns(source_sql,preserve_case=True))
                except ValueError:
                    # Physical SELECT * needs an independent source-schema contract.
                    role_evidence['source_output_columns'] = []
            if stage == 'requirement':
                decisions = self.private_source.get('migration_decisions') or {}
                role_evidence['pending_output_fields'] = sorted({
                    field for entry in decisions.get('decisions', [])
                    if entry.get('kind') == 'pending_output'
                    for field in entry.get('missing_output_fields', [])})
        # Versioned semantic metadata is generation-only and never widens execution scope.
        role_evidence.pop('source_semantic_context', None)
        if source_semantics is not None:
            from core.semantics.source_context import GENERATION_ROLES, validate_source_context
            if stage in GENERATION_ROLES:
                visible_refs = [row['ref_id'] for row in role_evidence.get('schema_records', [])]
                role_evidence['source_semantic_context'] = validate_source_context(source_semantics, visible_refs)
        # Private source input cannot bypass the reserved generation-only channel.
        role_evidence.pop('static_module_evidence', None)
        from report_agent.agents.static_context import STATIC_MODULE_ROLES
        if static_modules is not None and stage in STATIC_MODULE_ROLES:
            from report_agent.evidence.static_modules import project_static_module_evidence
            from report_agent.evidence.schema_scope import live_schema_contract
            selected = tuple(self.evidence_pack.selected_schema_refs
                if self.evidence_pack is not None and self.evidence_pack.preparation_mode == 'expert'
                else original_module_refs)
            contract = live_schema_contract(module_catalog, original_module_refs)
            if not contract:
                raise ValueError('Static module evidence requires the bound live catalog')
            role_evidence['static_module_evidence'] = project_static_module_evidence(
                static_modules, record_catalog=module_catalog, original_schema_refs=original_module_refs,
                selected_schema_refs=selected, source_catalog_hash=contract['source_catalog_hash'])
        if role_evidence.get('schema_records'):
            from report_agent.evidence.schema_scope import live_schema_contract
            visible_catalog={row['ref_id']: row for row in role_evidence['schema_records']}
            contract=live_schema_contract(visible_catalog, tuple(visible_catalog))
            if contract:
                role_evidence['physical_schema_contract']=contract
        return {
            "report_id": self.report_id,
            "source_mode": self.source_mode,
            "target_system": self.target_system,
            "source_report_id": self.source_report_id,
            "evidence": role_evidence,
            "max_rows": self.max_rows,
            "query_scope_mode": self.query_scope_mode,
            "row_budget_scope": report_scope_contract(self.query_scope_mode,self.max_rows),
            "retry_budget": self.retry_budget,
            "human_guides": guides if stage != 'reviewer' else [],
        }


def build_public_trace(artifacts, selected_stages=()) -> DecisionTrace:
    spec, plan, candidate, review = artifacts
    report_ids = {item.report_id for item in artifacts}
    if len(report_ids) != 1:
        raise ValueError("pipeline artifact report IDs must match")
    requirement_refs = (spec.source_report_id,) if spec.source_report_id else (
        f"request:{spec.report_id}",
    )
    hypothesis_refs = tuple(
        ref for item in plan.identifier_hypotheses for ref in item.evidence_refs
    )
    plan_refs = tuple(dict.fromkeys(
        plan.schema_refs + plan.mapping_evidence_refs + hypothesis_refs
    )) or (
        f"plan:{plan.report_id}",
    )
    worker_refs = candidate.assumptions or (f"sql-candidate:{candidate.report_id}",)
    review_refs = review.execution_refs or (f"review:{review.report_id}",)
    claims = [
        DecisionClaim("requirement", "Normalized the report requirement.", requirement_refs),
        DecisionClaim(
            "planner",
            "Planned the candidate from cited evidence; unresolved identifier "
            "hypotheses require authorized review." if plan.identifier_hypotheses else
            "Planned the candidate from cited schema evidence.",
            plan_refs,
            "warning" if plan.identifier_hypotheses else "info",
        ),
        DecisionClaim("worker", "Generated a read-only SQL candidate.", worker_refs),
        DecisionClaim("reviewer", "Prepared advisory review evidence for a human.", review_refs),
    ]
    if selected_stages:
        claims.insert(0, DecisionClaim(
            "supervisor",
            "Selected the controlled specialist sequence: " + ", ".join(selected_stages),
            ("trace:supervisor-selection",),
        ))
    return DecisionTrace(spec.report_id, tuple(claims))


class CodexVariantFactory:
    """Create A/B/C runners that all share one Codex runtime client."""

    def __init__(self, client, context: CodexAgentContext):
        self.client = client
        self.context = context

    def _agent(self, stage, prompt, codec, output_validator=None):
        shared_context = self.context.to_dict(stage)
        from report_agent.agents.prompts import prompt_for_query_scope
        from report_agent.execution.report_query_scope import REPORT_SCOPE_MODE
        if self.context.query_scope_mode==REPORT_SCOPE_MODE:
            prompt=prompt_for_query_scope(prompt,self.context.query_scope_mode)
            shared_context['validation_contract'] = VALIDATION_CONTRACT.replace(
                'Bounded SELECT and CTE use the same physical AST gate; a CTE must bound its outer SELECT.',
                'Report SELECT and CTE artifacts preserve authored business scope; a separate bounded wrapper uses the same physical AST gate.').replace(
                'invented columns and unbounded queries remain forbidden.',
                'invented columns remain forbidden. Unbounded report artifacts are never executable probes.')
        else:
            shared_context['validation_contract'] = VALIDATION_CONTRACT
        agent = CodexStageAgent(
            stage, prompt, codec, self.client, context=shared_context,
            output_validator=output_validator,
            output_normalizer=self._normalize_generated_output if stage in {'worker', 'monolithic'} else None,
            validation_feedback=stage in {"planner", "worker", "reviewer", "monolithic"},
        )
        return RetryingStageAgent(agent, self.context.retry_budget)

    def _normalize_generated_output(self, value, stage_input):
        from dataclasses import replace
        from report_agent.execution.projection import normalize_captured_projection
        from report_agent.evidence.schema_scope import complete_table_refs, table_owner
        visible = self.context.to_dict('worker')['evidence']
        if not visible.get('physical_schema_contract'):
            return value
        original_input = stage_input.original_input if isinstance(stage_input, RepairInput) else stage_input
        plan = value.query_plan if hasattr(value, 'sql_candidate') else original_input.query_plan
        candidate = value.sql_candidate if hasattr(value, 'sql_candidate') else value
        records = {row['ref_id']: row for row in visible['schema_records']}
        tables = {table_owner(ref) for ref in plan.schema_refs} - {None}
        refs = complete_table_refs(records, tables) if tables else ()
        sql = normalize_captured_projection(candidate.sql, records, refs)
        if sql == candidate.sql:
            return value
        candidate = replace(candidate, sql=sql)
        return replace(value, sql_candidate=candidate) if hasattr(value, 'sql_candidate') else candidate

    def _validate_plan(self, plan, _stage_input=None) -> None:
        pack = self.context.evidence_pack
        if pack is None:
            return
        allowed_schema = (
            pack.selected_schema_refs
            if pack.preparation_mode == "expert"
            else pack.candidate_schema_refs
        )
        allowed_mappings = (
            pack.selected_mapping_refs
            if pack.preparation_mode == "expert"
            else pack.candidate_mapping_refs
        )
        if not set(plan.schema_refs).issubset(allowed_schema):
            raise ValueError("query plan schema refs exceed frozen evidence")
        if not set(plan.mapping_evidence_refs).issubset(allowed_mappings):
            raise ValueError("query plan mapping refs exceed frozen evidence")
        allowed_evidence = set(allowed_schema) | set(allowed_mappings)
        visible = self.context.to_dict('planner')['evidence']
        allowed_evidence |= validated_supporting_refs(visible.get('runtime_observations'), allowed_schema)
        from report_agent.agents.static_context import static_module_supporting_refs
        static_support = static_module_supporting_refs(visible)
        allowed_evidence |= static_support
        closed = bool(visible.get('physical_schema_contract'))
        captured_identifiers = {
            _normalized_identifier(ref.split(':', 3)[-1])
            for ref in allowed_schema if ref.startswith(('schema:u9:table:', 'schema:u9:column:'))
        }
        direct_tables = {
            _normalized_identifier(ref.removeprefix("schema:u9:table:"))
            for ref in plan.schema_refs if ref.startswith("schema:u9:table:")
        }
        hypothesized_tables = {
            _normalized_identifier(item.physical_identifier)
            for item in plan.identifier_hypotheses
            if item.identifier_kind == "table"
        }
        seen = set()
        for hypothesis in plan.identifier_hypotheses:
            if set(hypothesis.evidence_refs) & static_support and not set(hypothesis.evidence_refs) & set(allowed_schema):
                raise ValueError('Static supporting citations require physical schema citations')
            invalid_refs = sorted(set(hypothesis.evidence_refs) - allowed_evidence)
            if invalid_refs:
                raise ValueError("hypothesis evidence refs exceed frozen evidence: " + ", ".join(invalid_refs[:8]) + "; use physical reference list or allowed_hypothesis_supporting_refs; pack IDs are not factual evidence")
            target = _normalized_identifier(hypothesis.physical_identifier)
            if closed and target not in captured_identifiers:
                raise ValueError('semantic hypotheses must use captured physical identifiers; request new discovery for missing tables/columns: '+hypothesis.physical_identifier)
            if target in seen:
                raise ValueError("duplicate hypothesis target")
            seen.add(target)
            if hypothesis.identifier_kind == "column":
                owner = target[:-1]
                if owner not in direct_tables | hypothesized_tables:
                    raise ValueError(
                        "hypothesized column table is not directly evidenced or hypothesized"
                    )

    def _validate_candidate(self, candidate, plan):
        physical = self._physical_evidence_available() or bool(plan.identifier_hypotheses)
        from report_agent.execution.report_query_scope import validate_generation_query, REPORT_SCOPE_MODE
        if physical or self.context.query_scope_mode==REPORT_SCOPE_MODE:
            visible = self.context.to_dict('worker')['evidence']
            if visible.get('physical_schema_contract'):
                from report_agent.evidence.schema_scope import complete_table_refs, sql_table_scope, table_owner
                captured=tuple(row['ref_id'] for row in visible['schema_records'])
                planned_tables={table_owner(ref) for ref in plan.schema_refs} - {None}
                refs=sql_table_scope(candidate.sql, complete_table_refs(captured, planned_tables))
                # Hypotheses explain meaning; they never authorize extra physical fields.
                hypotheses=()
            elif hasattr(self, '_validation_scope'):
                refs, hypotheses = self._validation_scope(plan, candidate.sql)
            else:
                refs, hypotheses = plan.schema_refs, plan.identifier_hypotheses
            validate_generation_query(candidate.sql, self.context.max_rows,
                candidate.dialect, refs, identifier_hypotheses=hypotheses,query_scope_mode=self.context.query_scope_mode)
        else:
            validate_read_only_sql(candidate.sql, self.context.max_rows, candidate.dialect)
            validate_sql_identifiers(candidate.sql, plan.schema_refs,
                identifier_hypotheses=plan.identifier_hypotheses, physical_required=False)
        if self.context.query_scope_mode==REPORT_SCOPE_MODE:
            from report_agent.execution.report_query_scope import validate_report_substance
            validate_report_substance(candidate.sql,self.context.max_rows)
        else:
            validate_substantive_report_sql(candidate.sql)
        source_sql = self.context.private_source.get('source_original_sql', self.context.private_source.get('source_sql'))
        if source_sql:
            verified=self.context.private_source.get('source_output_contract',{})
            from report_agent.reporting.template_output_scope import required_output_columns
            _validate_output_contract(source_sql, candidate.sql,source_columns=required_output_columns(verified) if verified.get('verified') is True or verified.get('requirements_only') is True else None)
        _validate_parameter_contract(self.context.private_source.get('source_parameters', ()), candidate.sql)

    def _validate_monolithic(self, value, _stage_input=None):
        self._validate_plan(value.query_plan)
        self._validate_candidate(value.sql_candidate, value.query_plan)
        if value.query_plan.identifier_hypotheses and value.review_evidence.verdict != 'needs_human':
            raise ValueError('identifier hypotheses require needs_human review')

    def _physical_evidence_available(self) -> bool:
        pack = self.context.evidence_pack
        if pack is None:
            return False
        refs = (
            pack.selected_schema_refs
            if pack.preparation_mode == "expert"
            else pack.candidate_schema_refs
        )
        return any(ref.startswith((
            "schema:u9:table:", "schema:u9:column:"
        )) for ref in refs)

    def _validate_worker(self, value, stage_input):
        if isinstance(stage_input, RepairInput):
            stage_input = stage_input.original_input
        if not isinstance(stage_input, WorkerInput):
            raise ValueError('worker validation requires WorkerInput')
        self._validate_candidate(value, stage_input.query_plan)

    def _validate_review(self, value, stage_input) -> None:
        if isinstance(stage_input, RepairInput):
            stage_input = stage_input.original_input
        if not isinstance(stage_input, ReviewInput):
            raise ValueError("review validation requires ReviewInput")
        if (
            stage_input.query_plan.identifier_hypotheses
            and value.verdict != "needs_human"
        ):
            raise ValueError("identifier hypotheses require needs_human review")

    def build(self, variant: ArchitectureVariant, *, initial_spec: ReportSpec | None = None):
        if variant == ArchitectureVariant.PIPELINE_A:
            return PipelineARunner(
                self._agent("requirement", REQUIREMENT_PROMPT, REPORT_SPEC_CODEC),
                self._agent(
                    "planner", PLANNER_PROMPT, QUERY_PLAN_CODEC, self._validate_plan
                ),
                self._agent(
                    "worker", WORKER_PROMPT, SQL_CANDIDATE_CODEC,
                    self._validate_worker,
                ),
                self._agent(
                    "reviewer", REVIEWER_PROMPT, REVIEW_EVIDENCE_CODEC,
                    self._validate_review,
                ),
                trace_builder=build_public_trace,
                retry_budget=self.context.retry_budget,
            )
        if variant == ArchitectureVariant.SUPERVISOR_B:
            specialists = {
                "planner": self._agent(
                    "planner", PLANNER_PROMPT, QUERY_PLAN_CODEC, self._validate_plan
                ),
                "worker": self._agent(
                    "worker", WORKER_PROMPT, SQL_CANDIDATE_CODEC,
                    self._validate_worker,
                ),
                "reviewer": self._agent(
                    "reviewer", REVIEWER_PROMPT, REVIEW_EVIDENCE_CODEC,
                    self._validate_review,
                ),
            }
            return SupervisorBRunner(
                self._agent(
                    "supervisor", SUPERVISOR_PROMPT, SUPERVISOR_DECISION_CODEC
                ),
                specialists,
                None,
                trace_builder=build_public_trace,
                requirement=self._agent(
                    "requirement", REQUIREMENT_PROMPT, REPORT_SPEC_CODEC
                ),
                retry_budget=self.context.retry_budget,
            )
        if variant == ArchitectureVariant.MONOLITHIC_C:
            return MonolithicCRunner(
                self._agent(
                    "monolithic", MONOLITHIC_PROMPT, MONOLITHIC_PROPOSAL_CODEC,
                    self._validate_monolithic,
                ),
                retry_budget=self.context.retry_budget,
            )
        raise ValueError(f"unsupported architecture variant: {variant}")
