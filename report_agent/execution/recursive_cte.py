"""Restore SQL Server's implicit recursive-CTE flag for scope analysis."""
from sqlglot import exp


def normalize_tsql_recursive_ctes(tree):
    """Annotate actual unqualified self references; emit no SQL changes.

    SQL Server omits RECURSIVE, while sqlglot requires this internal flag to
    resolve a recursive UNION branch against its anchor output. This grants no
    physical access: qualified names and every anchor/recursive physical leaf
    still go through the normal registry and column gates.
    """
    for clause in tree.find_all(exp.With):
        for cte in clause.expressions:
            body = cte.this
            if not isinstance(body, exp.Union):
                continue
            name = cte.alias_or_name.casefold()
            if any(not source.db and not source.catalog and source.name.casefold() == name
                   for source in body.expression.find_all(exp.Table)):
                clause.set('recursive', True)
                break
    return tree
