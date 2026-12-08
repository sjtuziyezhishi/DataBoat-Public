"""Closed procedural syntax for evaluator-only isolated snapshot replay.

This module parses but never executes company SQL. Dynamic text is deliberately
not authorized by parsing its containing string: runtime must capture and gate
the concrete text before sending it to a restricted scratch job connection.
"""
from dataclasses import dataclass
import hashlib
import re

import sqlglot
from sqlglot import exp
from sqlglot.tokens import TokenType

from report_agent.execution.function_policy import validate_registered_functions
from .registered_broker import bind_scalars
from .scratch_snapshots import identifier, column_type, column_identifier

_START = frozenset('DECLARE SET SELECT IF BEGIN END ELSE CREATE DROP EXEC EXECUTE RETURN INSERT UPDATE DELETE'.split())
_STRING_TOKENS = {TokenType.STRING, TokenType.NATIONAL_STRING, TokenType.IDENTIFIER}
_VAR = re.compile(r'@[A-Za-z_][A-Za-z0-9_]*\Z')


class _ControlTokenizer(sqlglot.Dialect.get_or_raise('tsql').tokenizer_class):
    # SQLGlot treats END as an opaque command and absorbs a following ELSE.
    # Closed control parsing requires lexical tokens for the entire block.
    COMMANDS = set()


@dataclass(frozen=True)
class ControlNode:
    kind: str
    sql: str = ''
    predicate: str = ''
    children: tuple = ()
    otherwise: tuple = ()


class _Reader:
    def __init__(self, source):
        self.source = source
        self.tokens = _ControlTokenizer().tokenize(source)
        if not self.tokens or len(self.tokens) > 20000:
            raise ValueError('Finite tokenized control programme required')
        self.i = 0

    def word(self, i=None):
        i = self.i if i is None else i
        if i >= len(self.tokens): return ''
        t = self.tokens[i]
        return '' if t.token_type in _STRING_TOKENS else t.text.upper()

    def skip(self):
        while self.i < len(self.tokens) and self.tokens[self.i].token_type == TokenType.SEMICOLON:
            self.i += 1

    def slice(self, start, end):
        if start >= end: raise ValueError('Empty control expression')
        return self.source[self.tokens[start].start:self.tokens[end - 1].end + 1]

    def boundary(self, start, *, predicate=False):
        depth = cases = 0
        for i in range(start, len(self.tokens)):
            t = self.tokens[i];word = self.word(i)
            if t.token_type == TokenType.L_PAREN: depth += 1
            elif t.token_type == TokenType.R_PAREN:
                depth -= 1
                if depth < 0: raise ValueError('Unbalanced control expression')
            elif depth == 0:
                if word == 'CASE': cases += 1
                elif word == 'END' and cases: cases -= 1
                elif not cases and (t.token_type == TokenType.SEMICOLON or word in _START): return i
        if depth or cases: raise ValueError('Unbalanced control expression')
        return len(self.tokens)

    def one(self, depth=0):
        if depth > 12: raise ValueError('Control nesting budget exceeded')
        self.skip();start = self.i;word = self.word()
        if word == 'BEGIN':
            self.i += 1;nodes = self.sequence(depth + 1, block=True)
            return ControlNode('block', children=nodes)
        if word == 'IF':
            self.i += 1;end = self.boundary(self.i, predicate=True)
            predicate = self.slice(self.i, end);self.i = end
            if self.word() not in _START - {'END', 'ELSE', 'DECLARE'}:
                raise ValueError('Explicit supported IF body required')
            child = self.one(depth + 1);self.skip();otherwise = ()
            if self.word() == 'ELSE':
                self.i += 1;otherwise = (self.one(depth + 1),)
            return ControlNode('if', predicate=predicate, children=(child,), otherwise=otherwise)
        if word in {'END', 'ELSE', ''}: raise ValueError('Unexpected control boundary')
        if word not in _START: raise ValueError('Unsupported control statement')
        self.i += 1;end = self.boundary(self.i)
        sql = self.slice(start, end);self.i = end
        return ControlNode(word.lower(), sql=sql)

    def sequence(self, depth=0, *, block=False):
        result = []
        while True:
            self.skip()
            if self.i == len(self.tokens):
                if block: raise ValueError('Unterminated BEGIN block')
                return tuple(result)
            if self.word() == 'END':
                if not block: raise ValueError('Unexpected END')
                self.i += 1;return tuple(result)
            result.append(self.one(depth))
            if len(result) > 100: raise ValueError('Control statement budget exceeded')


def _table_key(table):
    if not isinstance(table, exp.Table): raise ValueError('Explicit physical source required')
    if isinstance(table.this, exp.Dot):
        if not isinstance(table.this.this, exp.Identifier) or not isinstance(table.this.expression, exp.Identifier):
            raise ValueError('Opaque physical source forbidden')
        parts = (table.catalog, table.db, table.this.this.name, table.this.expression.name)
    elif isinstance(table.this, exp.Identifier):
        parts = (table.catalog, table.db, table.name)
    else: raise ValueError('Opaque physical source forbidden')
    return tuple(p.casefold() for p in parts)


def _bindings(bindings, input_tables):
    if not isinstance(bindings, dict) or not 1 <= len(bindings) <= 50:
        raise ValueError('Explicit finite snapshot object bindings required')
    result = {};destinations = set()
    for source, destination in bindings.items():
        trees = sqlglot.parse('SELECT 1 FROM ' + source, read='tsql')
        if len(trees) != 1 or not isinstance(trees[0],exp.Select):
            raise ValueError('Only one original object binding permitted')
        tree=trees[0]
        if any(tree.args.get(k) for k in ('where','joins','limit','order','group','having','with_')):
            raise ValueError('Object binding must not contain query clauses')
        sources = list(tree.find_all(exp.Table))
        if len(sources) != 1 or tree.sql(dialect='tsql').count(';'):
            raise ValueError('Invalid original object binding')
        key = _table_key(sources[0])
        if not isinstance(destination, str) or not re.fullmatch(r'(inputs|work)\.[A-Za-z_][A-Za-z0-9_]*', destination):
            raise ValueError('Confined snapshot destination required')
        schema, name = destination.split('.');identifier(name)
        if schema == 'inputs' and name not in input_tables:
            raise ValueError('Binding outside complete snapshots')
        if key in result or destination.casefold() in destinations:
            raise ValueError('Duplicate or ambiguous object binding')
        result[key] = destination;destinations.add(destination.casefold())
    return result


def _variable(node):
    if not isinstance(node, exp.Parameter) or not isinstance(node.this, exp.Var):
        raise ValueError('Only declared local scalar variables supported')
    name = '@' + node.this.name
    if not _VAR.fullmatch(name): raise ValueError('Invalid local variable')
    return name.casefold()


def _check_tree(tree, variables, bindings):
    for parameter in tree.find_all(exp.Parameter):
        if _variable(parameter) not in variables: raise ValueError('Undeclared scalar variable')
    for node in tree.walk():
        if isinstance(node, (exp.Command, exp.Placeholder, exp.With, exp.Returning, exp.Properties)):
            raise ValueError('Opaque command or unsupported source structure')
        if any(node.args.get(k) for k in ('options','for_','hint','hints','locks')): raise ValueError('Unsupported source execution options')
    validate_registered_functions(tree)
    for function in tree.find_all(exp.Func):
        name=function.name.upper() if isinstance(function,exp.Anonymous) else function.sql_name().upper()
        if name in {'DB_NAME','CONNECTIONPROPERTY'}:
            raise ValueError('Source identity functions require an explicit captured-context implementation')
    for table in tree.find_all(exp.Table):
        if _table_key(table) not in bindings: raise ValueError('Unbound source object')


def _owned_exists(predicate, bindings):
    """Recognize only the source's exact tempdb table-name existence guard."""
    tree = sqlglot.parse_one('SELECT 1 WHERE ' + predicate, read='tsql').args['where'].this
    if not isinstance(tree, exp.Exists): return None
    query = tree.this
    if not isinstance(query, exp.Select) or len(query.expressions) != 1: return None
    tables = list(query.find_all(exp.Table))
    if len(tables) != 1 or _table_key(tables[0]) != ('tempdb', '', 'sysobjects'): return None
    if (tables[0].alias or any(v for k,v in tables[0].args.items() if k not in {'this','db','catalog'})
            or query.args.get('limit') or query.args.get('distinct') or query.args.get('hint')):
        raise ValueError('Only an exact unbounded owned-table existence guard supported')
    projection = query.expressions[0];where = query.args.get('where')
    if (not isinstance(projection, exp.Column) or projection.table or projection.name.casefold() != 'name'
            or where is None or not isinstance(where.this, exp.EQ)
            or not isinstance(where.this.this, exp.Column) or where.this.this.table or where.this.this.name.casefold() != 'name'
            or not isinstance(where.this.expression, exp.Literal) or not where.this.expression.is_string
            or set(query.args) - {'kind','hint','distinct','expressions','limit','operation_modifiers','from_','where'}):
        raise ValueError('Unsupported tempdb existence guard')
    name = where.this.expression.this.casefold()
    destination = bindings.get(('tempdb', '', name))
    if destination is None or not destination.startswith('work.'):
        raise ValueError('Existence guard must address an explicitly owned work table')
    return destination


def compile_control_program(source, *, parameters, input_tables, object_bindings):
    """Compile the finite source grammar without executing source or dynamic SQL.

    The result is not an execution authorization. Runtime must recompile this
    source, verify pinned snapshots/source collation/clock, bind only the mapped
    objects, and gate concrete dynamic text before restricted scratch execution.
    """
    if not isinstance(source, str) or not source.strip() or len(source.encode('utf8')) > 256 * 1024:
        raise ValueError('Finite source programme required')
    if not isinstance(input_tables, list) or not 1 <= len(input_tables) <= 50:
        raise ValueError('Complete snapshot input allowlist required')
    for table in input_tables: identifier(table)
    bindings = _bindings(object_bindings, input_tables)
    bound = bind_scalars(source, parameters)
    nodes = _Reader(bound).sequence();variables = {};count = 0;dynamic_count = 0
    def validate(nodes, depth=0):
        nonlocal count, dynamic_count
        for node in nodes:
            count += 1
            if count > 100: raise ValueError('Programme statement budget exceeded')
            if node.kind == 'block': validate(node.children, depth + 1)
            elif node.kind == 'if':
                owned = _owned_exists(node.predicate, bindings)
                if owned is None:
                    predicate = sqlglot.parse_one('SELECT 1 WHERE ' + node.predicate, read='tsql')
                    _check_tree(predicate, variables, bindings)
                validate(node.children, depth + 1);validate(node.otherwise, depth + 1)
            elif node.kind == 'return':
                if node.sql.strip().upper() != 'RETURN': raise ValueError('Only bare RETURN supported')
            elif node.kind in {'exec','execute'}:
                match = re.fullmatch(r'EXEC(?:UTE)?\s*\(\s*(@[A-Za-z_][A-Za-z0-9_]*)\s*\)', node.sql, re.I)
                if not match or match[1].casefold() not in variables:
                    raise ValueError('Only captured declared-string dynamic execution supported')
                if not variables[match[1].casefold()].startswith(('VARCHAR(', 'NVARCHAR(')):
                    raise ValueError('Dynamic SQL requires a declared text variable')
                dynamic_count += 1
            else:
                tree = sqlglot.parse_one(node.sql, read='tsql')
                if node.kind == 'declare':
                    if depth or not isinstance(tree, exp.Declare) or len(tree.expressions) != 1:
                        raise ValueError('Only top-level individual scalar declarations supported')
                    item = tree.expressions[0];name = _variable(item.this)
                    kind = item.args['kind'].sql(dialect='tsql').upper()
                    if kind == 'INTEGER': kind = 'INT'
                    if item.args.get('default') is not None or name in variables or not re.fullmatch(r'INT|BIGINT|(?:N?VARCHAR)\((?:MAX|[1-9][0-9]{0,3})\)', kind):
                        raise ValueError('Unsupported or duplicate scalar declaration')
                    if kind.startswith('VARCHAR(') and kind != 'VARCHAR(MAX)' and int(kind[8:-1]) > 8000:
                        raise ValueError('Invalid varchar declaration width')
                    if kind.startswith('NVARCHAR(') and kind != 'NVARCHAR(MAX)' and int(kind[9:-1]) > 4000:
                        raise ValueError('Invalid nvarchar declaration width')
                    variables[name] = kind
                elif node.kind == 'set':
                    if re.fullmatch(r'SET\s+NOCOUNT\s+ON', node.sql, re.I): continue
                    if (not isinstance(tree, exp.Set) or len(tree.expressions) != 1
                            or not isinstance(tree.expressions[0].this, exp.EQ)):
                        raise ValueError('Only local scalar SET or NOCOUNT ON supported')
                    _variable(tree.expressions[0].this.this)
                    _check_tree(tree, variables, bindings)
                elif node.kind == 'select':
                    if not isinstance(tree, exp.Select) or tree.args.get('into'):
                        raise ValueError('Only SELECT assignments or an explicit result supported')
                    assignments = [isinstance(p, exp.EQ) and isinstance(p.this, exp.Parameter) for p in tree.expressions]
                    if any(assignments) and not all(assignments): raise ValueError('Mixed assignment/result SELECT forbidden')
                    _check_tree(tree, variables, bindings)
                elif node.kind in {'create','drop'}:
                    if not isinstance(tree, (exp.Create, exp.Drop)) or tree.args.get('kind') != 'TABLE':
                        raise ValueError('Only explicitly owned work table DDL supported')
                    target = tree.this.this if isinstance(tree.this, exp.Schema) else tree.this
                    destination = bindings.get(_table_key(target), '')
                    if not destination.startswith('work.') or tree.args.get('expression') is not None:
                        raise ValueError('Source mutation outside owned work table')
                    if isinstance(tree,exp.Create):
                        if not isinstance(tree.this,exp.Schema) or not tree.this.expressions:
                            raise ValueError('Explicit complete work column schema required')
                        for column in tree.this.expressions:
                            if not isinstance(column,exp.ColumnDef):raise ValueError('Unsupported work table constraint')
                            column_identifier(column.name)
                            kind=re.sub(r'\s+','',column.args['kind'].sql(dialect='tsql').lower())
                            if kind=='integer':kind='int'
                            if re.fullmatch(r'numeric\([0-9]+,[0-9]+\)',kind):kind='decimal'+kind[len('numeric'):]
                            column_type({'sql_type':kind,'collation':'Latin1_General_100_BIN2'})
                            if any(not isinstance(c.args.get('kind'),exp.NotNullColumnConstraint) for c in column.args.get('constraints',[])):
                                raise ValueError('Unsupported work column constraint')
                    _check_tree(tree, variables, bindings)
                else: raise ValueError('Unsupported procedural source statement')
    validate(nodes)
    return {'source_sha256': hashlib.sha256(source.encode()).hexdigest(),
            'bound_source_sha256': hashlib.sha256(bound.encode()).hexdigest(),
            'bound_source': bound, 'nodes': nodes, 'variables': variables,
            'bindings': bindings, 'statement_count': count, 'dynamic_count': dynamic_count,
            'sql_executed': False, 'source_equivalence_verified': False,
            'business_correctness_verified': False}
