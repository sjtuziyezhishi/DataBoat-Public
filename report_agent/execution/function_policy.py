"""Closed function authorization shared by registered and set-operation gates."""
from sqlglot import Dialect, exp
from sqlglot.errors import TokenError
from sqlglot.tokens import TokenType
from .safety import UnsafeQueryError

# Fail closed for unknown scalar functions, including parsed built-ins. DB_NAME
# is needed for the inherited constant-only connection preflight.
# SQL Server CHARINDEX is parsed as StrPosition with canonical STR_POSITION;
# its operands still pass the same function, namespace and column-lineage gates.
_FUNCTIONS = frozenset('ABS AVG CAST TRY_CAST CEIL CEILING COALESCE CONCAT CONVERT COUNT DATALENGTH DATE_ADD DATE_DIFF DATE_PART DAY EOMONTH CURRENT_TIMESTAMP LOWER TRIM LTRIM RTRIM MAX MIN MONTH NULLIF ROUND SUM UPPER YEAR LENGTH ISNULL TIME_TO_STR STR_TO_TIME STR_POSITION DB_NAME STRING_SPLIT LEFT RIGHT SUBSTRING REPLACE'.split())
_STRUCTURAL_FUNCTIONS = (exp.And, exp.Or, exp.Case, exp.If, exp.Exists, exp.RowNumber)
_CONNECTION_PROPERTIES = frozenset(('net_transport', 'protocol_type', 'auth_scheme',
                                  'local_net_address', 'local_tcp_port', 'client_net_address',
                                  'physical_net_transport'))


def validate_charindex_arity(raw_sql):
    """Check original CHARINDEX/STR_POSITION calls before a lossy AST decode.

    The T-SQL tokenizer keeps strings opaque and removes
    comments. Only commas at each targeted call's own parenthesis level count;
    other function syntax and SQL validity remain with the existing AST gates.
    """
    if not isinstance(raw_sql,str):
        raise UnsafeQueryError('Original SQL text required for CHARINDEX arity')
    try:
        tokens = Dialect.get_or_raise('tsql').tokenizer().tokenize(raw_sql)
    except (TokenError, ValueError) as error:
        raise UnsafeQueryError('Unable to tokenize original CHARINDEX SQL') from error
    frames = []
    active = []
    previous = None
    for token in tokens:
        kind = token.token_type
        if kind == TokenType.L_PAREN:
            targeted = (previous is not None and previous.token_type in {TokenType.VAR,TokenType.IDENTIFIER}
                and previous.text.upper() in {'CHARINDEX','STR_POSITION'})
            frame = {'arguments':1,'nonempty':False} if targeted else None
            frames.append(frame)
            if frame is not None:
                active.append(frame)
        elif kind == TokenType.R_PAREN:
            frame = frames.pop() if frames else None
            if frame is not None:
                if not frame['nonempty'] or frame['arguments'] not in {2,3}:
                    raise UnsafeQueryError('CHARINDEX requires exactly two or three nonempty arguments')
                active.pop()
        elif kind == TokenType.COMMA:
            frame = frames[-1] if frames else None
            if frame is not None:
                if not frame['nonempty']:
                    raise UnsafeQueryError('CHARINDEX arguments must be nonempty')
                frame['arguments'] += 1
                frame['nonempty'] = False
        elif active:
            active[-1]['nonempty'] = True
        previous = token
    if active:
        raise UnsafeQueryError('Unclosed CHARINDEX argument list')


def validate_registered_functions(tree, raw_sql=None):
    if raw_sql is not None:
        validate_charindex_arity(raw_sql)
    for func in tree.find_all(exp.Func):
        # sqlglot models these ordinary SQL structures as Func nodes too.
        # Their descendants still undergo function and physical lineage checks.
        if type(func) in _STRUCTURAL_FUNCTIONS:
            continue
        if isinstance(func, exp.Collate):
            # Only the statically named exact-byte transport collation is
            # registered; every operand still passes ordinary lineage gates.
            target = func.expression
            if not isinstance(target, exp.Var) or target.name != 'Latin1_General_BIN2':
                raise UnsafeQueryError('unregistered SQL collation')
            continue
        name = func.name.upper() if isinstance(func, exp.Anonymous) else func.sql_name().upper()
        if isinstance(func, exp.StrPosition) and func.args.get('occurrence') is not None:
            raise UnsafeQueryError('CHARINDEX has no occurrence argument in T-SQL')
        if name == 'CONNECTIONPROPERTY':
            args = func.expressions
            if (len(args) != 1 or not isinstance(args[0], exp.Literal)
                    or not args[0].is_string or args[0].this.casefold() not in _CONNECTION_PROPERTIES):
                raise UnsafeQueryError('CONNECTIONPROPERTY requires a known literal property')
            continue
        if name not in _FUNCTIONS:
            raise UnsafeQueryError('unregistered SQL function: ' + name)
    if any(isinstance(func.parent, exp.Dot) for func in tree.find_all(exp.Func)):
        raise UnsafeQueryError('qualified functions forbidden')
