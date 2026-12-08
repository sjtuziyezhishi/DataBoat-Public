"""Narrow semantic checks; not a proof of business parameter equivalence."""
from sqlglot import exp, parse_one
from sqlglot.errors import SqlglotError
from sqlglot.optimizer.scope import Scope, traverse_scope


def _null_projection(value, scope, seen):
    if len(seen) > 64:
        return False
    if isinstance(value, exp.Null):
        return True
    if isinstance(value, (exp.Alias, exp.Cast, exp.TryCast, exp.Paren)):
        return _null_projection(value.this, scope, seen)
    if isinstance(value, exp.Coalesce):
        return all(_null_projection(v, scope, seen) for v in [value.this, *value.expressions])
    if not isinstance(value, exp.Column):
        return False
    key = (id(scope), value.table.casefold(), value.name.casefold())
    if key in seen:
        return False
    seen = seen | {key}
    sources = scope.selected_sources
    if value.table:
        sources = {a: s for a, s in sources.items() if a.casefold() == value.table.casefold()}
    answers = []
    for _, (_, source) in sources.items():
        if not isinstance(source, Scope):
            # Without a catalog we cannot prove an unqualified physical column NULL.
            answers.append(False)
            continue
        if not isinstance(source.expression, exp.Select):
            # A set operation's first SELECT cannot prove every branch NULL.
            answers.append(False)
            continue
        projections = getattr(source.expression, 'selects', ())
        if source.outer_columns and any(v.is_star for v in projections):
            # Positional aliases apply after catalog-dependent star expansion.
            answers.append(False)
            continue
        names = source.outer_columns or [v.alias_or_name for v in projections]
        matches = [v for name, v in zip(names, projections) if name.casefold() == value.name.casefold()]
        if len(matches) == 1:
            answers.append(_null_projection(matches[0], source, seen))
        elif value.table or any(isinstance(v, exp.Star) or v.is_star for v in projections):
            answers.append(False)
    return len(answers) == 1 and answers[0]


def validate_runtime_parameters(sql, parameters):
    """Reject a proved NULL IN STRING_SPLIT(@parameter), including CTE aliases.

    Do not rewrite SQL or infer a missing mapping. Unknown expressions are left to
    physical validation and independent semantic review, rather than guessed NULL.
    """
    required = {str(p).casefold() for p in parameters}
    try:
        tree = parse_one(sql, read='tsql')
    except SqlglotError as exc:
        raise ValueError('could not parse runtime parameter contract') from exc
    actual = {p.name.casefold() for p in tree.find_all(exp.Parameter)}
    undeclared = sorted(actual - required)
    if undeclared:
        raise ValueError('undeclared runtime parameters: ' + ', '.join(undeclared))
    missing = sorted(required - actual)
    if missing:
        raise ValueError('missing source runtime parameters: ' + ', '.join(missing))
    for scope in traverse_scope(tree):
        for predicate in scope.expression.find_all(exp.In):
            if predicate.find_ancestor(exp.Select) is not scope.expression:
                continue
            query = predicate.args.get('query')
            if query is None:
                continue
            used = set()
            for function in query.find_all(exp.Anonymous):
                if function.name.casefold() != 'string_split':
                    continue
                for arg in function.expressions[:1]:
                    used.update(p.name.casefold() for p in arg.find_all(exp.Parameter))
            if used & required and _null_projection(predicate.this, scope, set()):
                raise ValueError('runtime list filter compares a constant NULL; use a verified physical field or disclose an unsupported parameter')
