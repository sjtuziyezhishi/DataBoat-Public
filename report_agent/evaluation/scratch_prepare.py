"""Evaluator-only static preparation; never connects to a database.

Closed grammar: semicolon-separated static statements, DECLARE of uninitialized
nvarchar(max), SET of string literals/initialized string variables joined by +,
and EXEC(<that same string expression>). Dynamic text may contain only static
statements. No SQL variable substitution, scalar SELECT assignments, branches,
loops, comments, procedure execution or external object remapping is supported.
The existing scratch policy is always applied to the final explicit program.
"""
import hashlib
import re

import sqlglot
from sqlglot import exp

from .scratch_program import validate_scratch_program
from .scratch_snapshots import identifier

_LIMIT = 256 * 1024
_VAR = r'@[A-Za-z_][A-Za-z0-9_]*'


def _split(text, delimiter):
    """Split outside quoted strings/identifiers; refuse comments/opaque quoting."""
    result, start, i = [], 0, 0
    while i < len(text):
        char = text[i]
        if char in "'[\"":
            end = ']' if char == '[' else char
            i += 1
            while i < len(text):
                if text[i] == end:
                    if i + 1 < len(text) and text[i + 1] == end:
                        i += 2
                        continue
                    break
                i += 1
            else:
                raise ValueError('Unterminated scratch literal or identifier')
        elif text.startswith(('--', '/*'), i):
            raise ValueError('Comments are outside preparation grammar')
        elif char == delimiter:
            result.append(text[start:i].strip())
            start = i + 1
        i += 1
    result.append(text[start:].strip())
    return result


def _string(expression, variables):
    parts = _split(expression, '+')
    values = []
    for part in parts:
        literal = re.fullmatch(r"[Nn]?'((?:[^']|'')*)'", part, re.S)
        if literal:
            if not part.lower().startswith('n') and not literal[1].isascii():
                raise ValueError('Non-Unicode codepage conversion unsupported')
            values.append(literal[1].replace("''", "'"))
        elif re.fullmatch(_VAR, part) and variables.get(part.casefold()) is not None:
            values.append(variables[part.casefold()])
        else:
            raise ValueError('Only initialized static string expressions supported')
        if sum(len(v.encode('utf8')) for v in values) > _LIMIT:
            raise ValueError('Static expansion byte budget exceeded')
        # A literal-only intermediate concatenation can truncate before SET's
        # nvarchar(max) assignment. Refuse that boundary rather than emulating
        # type promotion/collation rules incompletely.
        if sum(len(v.encode('utf-16-le')) // 2 for v in values) > 4000:
            raise ValueError('Static string expression exceeds 4000 UTF-16 units')
    return ''.join(values)


def _object(name):
    # Bindings are deliberately narrower than SQL Server identifiers. No remote
    # databases, temporary-table spelling, implicit schema or SQL fragments.
    if not isinstance(name, str) or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*\.[A-Za-z_][A-Za-z0-9_]*', name):
        raise ValueError('Explicit simple two-part object binding required')
    schema, table = name.split('.')
    identifier(schema)
    identifier(table)
    return schema.casefold(), table.casefold()


def prepare_scratch_program(source, *, input_tables, object_bindings):
    """Return source/expanded/prepared hashes and a policy-validated SQL batch.

    Bindings are exact logical schema.table -> inputs.table or work.table.
    They are an evaluator-owned declaration, never inferred from names or data.
    The caller must still provision a restricted independent scratch identity.
    This is not an execution receipt or proof of source/result equivalence.
    """
    if not isinstance(source, str) or not source.strip() or len(source.encode('utf8')) > _LIMIT:
        raise ValueError('Finite source program required')
    if not isinstance(object_bindings, dict) or len(object_bindings) > 100:
        raise ValueError('Finite explicit object bindings required')
    if not isinstance(input_tables, list) or not input_tables:
        raise ValueError('Explicit input tables required')
    for name in input_tables:
        identifier(name)
    bindings, targets = {}, set()
    inputs = {name.casefold() for name in input_tables}
    for logical, local in object_bindings.items():
        key, destination = _object(logical), _object(local)
        if key in bindings or destination in targets:
            raise ValueError('Duplicate or ambiguous object binding')
        if destination[0] not in {'inputs', 'work'} or destination[0] == 'inputs' and destination[1] not in inputs:
            raise ValueError('Binding outside declared snapshots or owned work schema')
        bindings[key] = destination
        targets.add(destination)

    variables, expanded = {}, []
    statements = _split(source, ';')
    if len(statements) > 101:
        raise ValueError('Preparation statement budget exceeded')
    for statement in statements:
        if not statement:
            continue
        declaration = re.fullmatch(rf'DECLARE\s+({_VAR})\s+nvarchar\s*\(\s*max\s*\)', statement, re.I)
        assignment = re.fullmatch(rf'SET\s+({_VAR})\s*=\s*(.+)', statement, re.I | re.S)
        execution = re.fullmatch(r'EXEC(?:UTE)?\s*\((.*)\)', statement, re.I | re.S)
        if declaration:
            key = declaration[1].casefold()
            if key in variables:
                raise ValueError('Duplicate static variable declaration')
            variables[key] = None
        elif assignment:
            key = assignment[1].casefold()
            if key not in variables:
                raise ValueError('Undeclared static variable')
            variables[key] = _string(assignment[2], variables)
        elif execution:
            # Never recursively interpret dynamic SQL, even if it is static.
            expanded.extend(s for s in _split(_string(execution[1], variables), ';') if s)
        else:
            expanded.append(statement)
        if sum(len(s.encode('utf8')) + 1 for s in expanded) > _LIMIT:
            raise ValueError('Expanded program byte budget exceeded')
    expanded_sql = ';'.join(expanded) + ';'
    try:
        trees = sqlglot.parse(expanded_sql, read='tsql')
    except sqlglot.errors.SqlglotError as error:
        raise ValueError('Invalid expanded program') from error
    if not trees or any(tree is None for tree in trees):
        raise ValueError('Empty expanded program')
    for tree in trees:
        renamed = {key[1] for key, destination in bindings.items() if key[1] != destination[1]}
        for column in tree.find_all(exp.Column):
            if column.db or column.catalog or column.table.casefold() in renamed:
                raise ValueError('Qualified column requires unsupported scope-aware rebinding')
        for table in tree.find_all(exp.Table):
            key = (table.db.casefold(), table.name.casefold())
            if not table.catalog and key in bindings:
                schema, name = bindings[key]
                table.set('db', exp.to_identifier(schema))
                table.set('this', exp.to_identifier(name))
    sql = '; '.join(tree.sql(dialect='tsql') for tree in trees) + ';'
    policy = validate_scratch_program(sql, input_tables=input_tables)
    digest = lambda value: hashlib.sha256(value.encode('utf8')).hexdigest()
    return {**policy, 'source_sha256': digest(source),
            'expanded_sql': expanded_sql, 'expanded_sha256': digest(expanded_sql),
            'object_bindings': dict(object_bindings), 'preparation_version': 1,
            'source_equivalence_verified': False}
