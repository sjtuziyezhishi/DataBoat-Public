"""Pure evaluator-only native batch compiler. Output SQL is private, never executed.

Compilation proves a closed namespace transformation, not source consistency,
execution equivalence, or permission to score a report.
"""
import hashlib
import json
import re
from datetime import datetime
from collections import Counter

import sqlglot
from sqlglot import exp

from .scratch_control import compile_control_program, _owned_exists, _table_key, _check_tree
from .scratch_program import validate_scratch_program


def _sha(value):
    return hashlib.sha256(value.encode('utf8')).hexdigest()


def _fingerprint(value):
    return _sha(json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(',', ':')))


def apply_measured_clock(sql, clock_context=None):
    """Explicit common benchmark clock, changing only parsed clock spans.

    Original source/capture strings remain independently fingerprinted. A shared
    evaluator anchor is a declared scenario, never historical session proof.
    """
    if clock_context is None:
        return sql
    if (not isinstance(clock_context, dict) or set(clock_context) != {'clock_policy','local_datetime'}
            or clock_context['clock_policy'] != 'shared_evaluator_anchor'
            or not isinstance(clock_context['local_datetime'], str)
            or not re.fullmatch(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,3})?',clock_context['local_datetime'])):
        raise ValueError('Explicit shared evaluator datetime anchor required')
    datetime.fromisoformat(clock_context['local_datetime'])
    trees = sqlglot.parse(sql, read='tsql')
    edits=[]
    keyword_spans=iter((t.start,t.end+1) for t in sqlglot.Tokenizer(dialect='tsql').tokenize(sql)
        if t.token_type.name=='CURRENT_TIMESTAMP')
    for tree in trees:
        if tree is None:
            continue
        for node in tree.find_all(exp.Func):
            name = node.name.upper() if isinstance(node, exp.Anonymous) else node.sql_name().upper()
            if name in {'GETUTCDATE','SYSUTCDATETIME','SYSDATETIME','SYSDATETIMEOFFSET'}:
                raise ValueError('Clock function is outside the declared local GETDATE anchor policy')
            if isinstance(node,exp.CurrentTimestamp):
                start,end=node.meta.get('start'),node.meta.get('end')
                if type(start) is not int or type(end) is not int:
                    try:start,end=next(keyword_spans)
                    except StopIteration:raise ValueError('Clock expression has no exact lexical span') from None
                else:end+=1
                match=re.match(r'\s*\(\s*\)',sql[end:])
                if match:end+=match.end()
                original=sql[start:end]
                if not re.fullmatch(r'(?:GETDATE\s*\(\s*\)|CURRENT_TIMESTAMP(?:\s*\(\s*\))?)',original,re.I):
                    raise ValueError('Unproved clock token spelling')
                edits.append((start,end,"CONVERT(datetime,N'"+clock_context['local_datetime']+"',126)"))
    for start,end,replacement in sorted(set(edits),reverse=True):
        sql=sql[:start]+replacement+sql[end:]
    return sql


def _mapped(sql, bindings):
    """Replace only lexical physical table spans; retain all source expressions."""
    trees = sqlglot.parse(sql, read='tsql')
    if len(trees) != 1 or trees[0] is None:
        raise ValueError('One explicit source statement required')
    tree = trees[0]
    # Aliasing preserves table.column, but cannot preserve database.table.column.
    # Reject this unproved shape rather than changing expression text.
    for column in tree.find_all(exp.Column):
        if column.db or column.catalog:
            raise ValueError('Multipart column qualification is not proved by native binding')
    edits = []
    for table in tree.find_all(exp.Table):
        destination = bindings.get(_table_key(table))
        if destination is None:
            raise ValueError('Unbound source object')
        identifiers = []
        for key in ('this', 'db', 'catalog'):
            part = table.args.get(key)
            if isinstance(part, exp.Expression):
                identifiers.extend(part.find_all(exp.Identifier))
        if not identifiers or any('start' not in part.meta for part in identifiers):
            raise ValueError('Physical object has no proven lexical span')
        start = min(part.meta['start'] for part in identifiers)
        end = max(part.meta['end'] for part in identifiers) + 1
        target = tree.this.this if isinstance(tree.this, exp.Schema) else tree.this
        is_target = isinstance(tree, (exp.Create, exp.Drop, exp.Insert, exp.Delete, exp.Update)) and table is target
        replacement = destination
        if not is_target and not table.alias:
            replacement += ' AS [' + table.name.replace(']', ']]') + ']'
        edits.append((start, end, replacement))
    for start, end, replacement in sorted(edits, reverse=True):
        sql = sql[:start] + replacement + sql[end:]
    return sql


def _gate(sql, input_tables, variables):
    """Run shared closed scratch policy on a nonexecuted scalar-free copy."""
    tree = sqlglot.parse_one(sql, read='tsql')
    for parameter in tree.find_all(exp.Parameter):
        if '@' + parameter.name.casefold() not in variables:
            raise ValueError('Undeclared captured scalar')
    tree = tree.transform(lambda n: exp.Null() if isinstance(n, exp.Parameter) else n)
    if isinstance(tree, exp.Select):
        tree.set('expressions', [p.expression.copy() if isinstance(p, exp.EQ) and isinstance(p.this, exp.Null) else p for p in tree.expressions])
    validation = tree.sql(dialect='tsql')
    if not isinstance(tree, exp.Select):
        validation += '; SELECT 1 AS native_compiler_sentinel'
    validate_scratch_program(validation, input_tables=input_tables)


def compile_native_bound_batch(source, *, parameters, input_tables, object_bindings, captures, clock_context=None):
    """Return a single guarded batch and fingerprint inventory, without execution.

    captures is a list of {statement_sha256, text, text_sha256}. Statement hashes
    address the parameter-bound ControlNode.sql spelling (without terminator).
    text hashes use UTF-8; native equality guards use exact UTF-16LE bytes.
    Repeated identical EXEC spellings cannot be captured ambiguously.
    """
    apply_measured_clock('SELECT GETDATE() AS clock_policy_validation',clock_context)
    plan = compile_control_program(source, parameters=parameters, input_tables=input_tables,
                                   object_bindings=object_bindings)
    if not isinstance(captures, list) or len(captures) > 100:
        raise ValueError('Finite explicit capture list required')
    registered = {}
    for capture in captures:
        if not isinstance(capture, dict) or set(capture) != {'statement_sha256', 'text', 'text_sha256'}:
            raise ValueError('Only original pinned dynamic text accepted')
        key, text = capture['statement_sha256'], capture['text']
        if (not isinstance(key, str) or not re.fullmatch('[a-f0-9]{64}', key)
                or not isinstance(text, str) or not text.strip() or len(text.encode('utf8')) > 256*1024
                or capture['text_sha256'] != _sha(text) or key in registered):
            raise ValueError('Invalid or duplicate pinned capture')
        registered[key] = capture
    occurrences = Counter()
    def inventory(nodes):
        for node in nodes:
            if node.kind in {'exec', 'execute'}:
                occurrences[_sha(node.sql)] += 1
            inventory(node.children)
            inventory(node.otherwise)
    inventory(plan['nodes'])
    if any(occurrences[key] != 1 for key in registered):
        raise ValueError('Extra or ambiguous dynamic capture')
    guards = []
    def emit(nodes):
        output = []
        for node in nodes:
            if node.kind == 'block':
                output.append('BEGIN\n' + emit(node.children) + '\nEND;')
            elif node.kind == 'if':
                owned = _owned_exists(node.predicate, plan['bindings'])
                predicate = ("OBJECT_ID(N'" + owned + "',N'U') IS NOT NULL") if owned else apply_measured_clock(_mapped('SELECT 1 WHERE ' + node.predicate, plan['bindings']),clock_context)[len('SELECT 1 WHERE '):]
                value = 'IF ' + predicate + '\nBEGIN\n' + emit(node.children) + '\nEND'
                if node.otherwise:
                    value += '\nELSE\nBEGIN\n' + emit(node.otherwise) + '\nEND'
                output.append(value + ';')
            elif node.kind in {'exec', 'execute'}:
                key = _sha(node.sql)
                capture = registered.get(key)
                if capture is None:
                    guards.append({'statement_sha256': key, 'state': 'uncaptured_fail_closed'})
                    output.append("THROW 51000,N'Uncaptured native dynamic statement',1;")
                    continue
                text = capture['text']
                tree = sqlglot.parse_one(text, read='tsql')
                _check_tree(tree, plan['variables'], plan['bindings'])
                bound = apply_measured_clock(_mapped(text, plan['bindings']),clock_context)
                _gate(bound, input_tables, plan['variables'])
                # EXEC starts a separate native variable scope. Captured SQL may
                # not refer to outer local variables without explicit bindings.
                if list(tree.find_all(exp.Parameter)):
                    raise ValueError('Captured dynamic local variable scope unsupported')
                variable = re.search(r'@[A-Za-z_][A-Za-z0-9_]*', node.sql)[0]
                raw = text.encode('utf-16le')
                converted = 'CONVERT(nvarchar(max),' + variable + ')'
                output.append('IF ' + variable + ' IS NULL OR DATALENGTH(' + converted + ') <> ' + str(len(raw))
                    + ' OR CONVERT(varbinary(max),' + converted + ') <> 0x' + raw.hex()
                    + "\nBEGIN\nTHROW 51000,N'Native dynamic text differs from pinned capture',1;\nEND;\n"
                    + "EXEC(N'" + bound.replace("'", "''") + "');")
                guards.append({'statement_sha256': key, 'text_sha256': capture['text_sha256'],
                    'utf16le_sha256': hashlib.sha256(raw).hexdigest(), 'utf16le_length': len(raw),
                    'bound_sql_sha256': _sha(bound), 'state': 'native_exact_bytes_guard'})
            else:
                sql = apply_measured_clock(_mapped(node.sql, plan['bindings']),clock_context)
                if node.kind in {'select', 'create', 'drop'}:
                    _gate(sql, input_tables, plan['variables'])
                output.append(sql + ';')
        return '\n'.join(output)
    sql = emit(plan['nodes'])
    return {'sql': sql, 'sql_sha256': _sha(sql), 'source_sha256': plan['source_sha256'],
        'bound_source_sha256': plan['bound_source_sha256'], 'parameters_sha256': _fingerprint(parameters),
        'bindings_sha256': _fingerprint(object_bindings), 'captures_sha256': _fingerprint(captures),
        'guards': guards, 'clock_context': clock_context, 'clock_context_sha256': _fingerprint(clock_context),
        'sql_executed': False, 'comparison_authorized': False,
        'source_equivalence_verified': False, 'business_correctness_verified': False}
