"""Classify allowlisted built-in table sources for validation, never execution."""
from sqlglot import exp
from report_agent.execution.safety import UnsafeQueryError

TABLE_SOURCE_CONTRACT = (' The shared gate recognizes unqualified two-argument STRING_SPLIT as a built-in '
 'derived table source with only the value column; it is not a physical catalog table. '
 'Input may be a parameter, literal, NULL or authorized physical column; the separator must be a one-character '
 'literal. Physical input dependencies are still checked. Schema-qualified/unknown table functions and the '
 'ordinal third-argument form are not enabled by this U9 contract. Preserve meaningful empty-filter semantics.')


def normalize_builtin_table_sources(statement):
    """Return a validation copy retaining STRING_SPLIT input lineage and value schema.

    The original SQL must be executed unchanged. This projection models dependency
    and output names only; it does not simulate splitting or assert business meaning.
    Unknown/function-qualified sources fail closed, rather than gaining table access.
    """
    tree=statement.copy()
    # Qualification may discard multipart column prefixes. Check them first,
    # including correlated function inputs, before resolving physical lineage.
    for column in tree.find_all(exp.Column):
        if column.catalog or (column.db and column.db.casefold()!='dbo'):
            raise UnsafeQueryError('cross database/schema column access forbidden')
    names={n.name.casefold() for n in tree.find_all(exp.Identifier)}
    counter=0
    for source in list(tree.find_all(exp.Table, exp.Lateral)):
        function=source.this
        if isinstance(source,exp.Table) and isinstance(function,exp.Identifier):
            continue
        if isinstance(source,exp.Lateral) and isinstance(function,exp.Subquery):
            continue
        if not isinstance(function,exp.Anonymous) or function.name.casefold()!='string_split':
            raise UnsafeQueryError('unsupported built-in table source')
        if source.args.get('db') or source.args.get('catalog'):
            raise UnsafeQueryError('qualified table functions are not allowed')
        args=function.expressions
        if len(args)!=2:
            raise UnsafeQueryError('STRING_SPLIT supports exactly two arguments in this U9 contract')
        if not isinstance(args[0],(exp.Parameter,exp.Literal,exp.National,exp.Null,exp.Column)):
            raise UnsafeQueryError('unsupported STRING_SPLIT input expression')
        delimiter=args[1]
        if (not isinstance(delimiter,(exp.Literal,exp.National))
                or (isinstance(delimiter,exp.Literal) and not delimiter.is_string)
                or not isinstance(delimiter.this,str) or len(delimiter.this)!=1 or delimiter.this=='\0'):
            raise UnsafeQueryError('STRING_SPLIT separator must be a single literal character')
        alias=source.args.get('alias')
        if alias is not None and alias.args.get('columns'):
            raise UnsafeQueryError('STRING_SPLIT column renaming is unsupported')
        projection=exp.Select(expressions=[exp.alias_(args[0].copy(),'value')])
        derived=exp.Subquery(this=projection)
        if isinstance(source,exp.Lateral):
            source.set('this',derived)
        else:
            if alias is None:
                while True:
                    counter+=1;name=f'__builtin_split_{counter}'
                    if name.casefold() not in names:break
                names.add(name.casefold())
                alias=exp.TableAlias(this=exp.to_identifier(name))
            derived.set('alias',alias.copy())
            source.replace(derived)
    return tree
