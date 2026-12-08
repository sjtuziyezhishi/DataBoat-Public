"""Infer output kinds from frozen physical metadata, including derived scopes.

This is a conservative type adapter, not SQL authorization or a result receipt.
Callers still run the physical read-only gate and exact server serialization.
Unsupported/ambiguous types fail; preview JSON values never establish types.
"""
import sqlglot
from sqlglot import exp
from sqlglot.optimizer.qualify import qualify
from sqlglot.optimizer.annotate_types import annotate_types
from report_agent.execution.recursive_cte import normalize_tsql_recursive_ctes


def infer_output_types(sql, catalog):
    try:
        tree=sqlglot.parse_one(sql,read='tsql')
        if not isinstance(tree,exp.Select):raise ValueError('One SELECT required')
        normalize_tsql_recursive_ctes(tree)
        names=[e.alias_or_name for e in tree.expressions]
        if not names or any(not n or n=='*' for n in names) or len(set(names))!=len(names):
            raise ValueError('Explicit unique output names required')
        schema={}
        for row in catalog:
            if row.get('TABLE_SCHEMA','dbo').casefold()!='dbo':continue
            schema.setdefault(row['TABLE_NAME'].casefold(),{})[row['COLUMN_NAME'].casefold()]=row['DATA_TYPE']
        qualified=qualify(tree.copy(),dialect='tsql',schema=schema,
                          validate_qualify_columns=True,quote_identifiers=False)
        def tsql_type_semantics(node):
            # sqlglot represents ISNULL as Coalesce, but SQL Server takes the
            # first argument's type. Only literal NULL uses the replacement's
            # type; ISNULL(NULL,NULL) has type int. This transform is applied
            # to the inference copy only, never to executed SQL or values.
            if isinstance(node,exp.Coalesce) and node.args.get('is_null'):
                first=node.this
                if not isinstance(first,exp.Null):return first.copy()
                replacement=node.expressions[0]
                return exp.cast('NULL','INT',dialect='tsql') if isinstance(replacement,exp.Null) else replacement.copy()
            return node
        # A transform replacing an outer node skips its replacement's children.
        # Resolve innermost ISNULL nodes first to preserve nested first types.
        for node in reversed(list(qualified.find_all(exp.Coalesce))):
            if node.args.get('is_null'):node.replace(tsql_type_semantics(node))
        def explicit_tsql_types(node):
            # These SQL Server result types are explicit, independent of physical
            # input types. Qualify first so substitutions cannot hide bad columns.
            # Casts exist only in this inference copy and propagate across scopes.
            if isinstance(node,exp.Convert) and isinstance(node.this,exp.DataType):
                return exp.Cast(this=node.expression.copy(),to=node.this.copy())
            if isinstance(node,exp.National):
                return exp.Cast(this=exp.Literal.string(node.this),
                                to=exp.DataType.build('nvarchar',dialect='tsql'))
            if isinstance(node,exp.Window) and isinstance(node.this,exp.RowNumber):
                return exp.cast('NULL','BIGINT',dialect='tsql')
            return node
        qualified=qualified.transform(explicit_tsql_types)
        # sqlglot does not propagate SELECT output types through a Lateral
        # wrapper. Physical and correlated columns have already been qualified.
        # Expose that SELECT as a derived scope in this inference-only copy;
        # neither the executed APPLY nor its cardinality/filters are changed.
        for lateral in reversed(list(qualified.find_all(exp.Lateral))):
            relation=lateral.this
            if isinstance(relation,exp.Subquery) and isinstance(relation.this,exp.Select):
                relation=relation.copy()
                if lateral.args.get('alias') is not None:
                    relation.set('alias',lateral.args['alias'].copy())
                lateral.replace(relation)
        typed=annotate_types(qualified,schema=schema,dialect='tsql')
        kinds=[]
        for output in typed.expressions:
            value=output.type
            if value is None:raise ValueError('Uncertified expression type')
            t=value.sql(dialect='tsql').lower()
            base=t.partition('(')[0].strip()
            if base in {'nvarchar','varchar','nchar','char','text','ntext'}:kind='text'
            elif base in {'bigint','int','integer','smallint','tinyint'}:kind='integer'
            elif base in {'decimal','numeric','money','smallmoney'}:kind='decimal'
            elif base in {'bit'}:kind='boolean'
            elif base in {'binary','varbinary','image'}:kind='binary'
            elif base=='date':kind='date'
            elif base in {'datetime','datetime2','smalldatetime'}:kind='datetime'
            else:raise ValueError('Unsupported or ambiguous output type')
            kinds.append(kind)
        return [{'name':name,'type':kind} for name,kind in zip(names,kinds)]
    except (sqlglot.errors.SqlglotError,KeyError,TypeError) as error:
        raise ValueError('Output type cannot be derived from frozen physical metadata') from error
