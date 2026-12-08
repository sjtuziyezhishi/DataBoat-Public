"""Keep known native identities separate while legacy mappings remain pending."""
import sqlglot
from sqlglot import exp


def label_missing_identity(sql, *, output_name, legacy_column, native_column, prefix):
    """Rewrite one grouped output, without claiming a legacy/native equivalence.

    A blank legacy identity otherwise combines unrelated native entities. The caller
    must establish that the native column is the correct entity key and disclose the
    temporary label. This function does not discover mappings or execute SQL.
    """
    statements = sqlglot.parse(sql, read='tsql')
    if len(statements) != 1 or not isinstance(statements[0], exp.Select):
        raise ValueError('one grouped SELECT required')
    tree = statements[0]
    legacy = sqlglot.parse_one(legacy_column, read='tsql')
    native = sqlglot.parse_one(native_column, read='tsql')
    if not isinstance(legacy, exp.Column) or not isinstance(native, exp.Column):
        raise ValueError('identity columns required')
    if not isinstance(prefix, str) or not prefix.strip():
        raise ValueError('explicit pending label required')

    def canonical(node):
        return node.sql(dialect='tsql', normalize=True)

    wanted = canonical(legacy)
    outputs = [x for x in tree.expressions if x.alias_or_name.casefold() == output_name.casefold()]
    if len(outputs) != 1 or not isinstance(outputs[0], exp.Alias) or canonical(outputs[0].this) != wanted:
        raise ValueError('requested output must select the legacy identity directly')
    group = tree.args.get('group')
    if group is None or sum(canonical(x) == wanted for x in group.expressions) != 1:
        raise ValueError('legacy identity must occur once in outer grouping')
    # Parse the column structure; insert user text only as a literal AST node.
    template = sqlglot.parse_one(
        "CASE WHEN NULLIF(LTRIM(RTRIM(__legacy)), N'') IS NOT NULL THEN __legacy "
        "WHEN NULLIF(LTRIM(RTRIM(__native)), N'') IS NOT NULL "
        "THEN CONCAT('__prefix', __native) ELSE NULL END", read='tsql')

    def replace(node):
        if isinstance(node, exp.Column) and node.name == '__legacy':
            return legacy.copy()
        if isinstance(node, exp.Column) and node.name == '__native':
            return native.copy()
        if isinstance(node, exp.Literal) and node.is_string and node.this == '__prefix':
            return exp.National(this=prefix)
        return node

    fallback = template.transform(replace)
    outputs[0].set('this', fallback.copy())
    group.set('expressions', [fallback.copy() if canonical(x) == wanted else x for x in group.expressions])
    return tree.sql(dialect='tsql')
