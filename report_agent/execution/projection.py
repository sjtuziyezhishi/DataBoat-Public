"""Deterministic projection expansion shared by generation and scoring."""
import sqlglot
from sqlglot import exp
from .recursive_cte import normalize_tsql_recursive_ctes


def expand_simple_stars(tree, resources, default_database):
    """Expand determinate scope projections without renaming or deduplicating.

    Physical order comes only from captured ordinals. Derived/CTE order comes
    from inner projection order, optionally overridden by an exact alias list.
    All physical authorization still occurs through the registered gate later.
    """
    from sqlglot.optimizer.scope import Scope, traverse_scope
    tree=normalize_tsql_recursive_ctes(tree.copy())
    outputs={};widths={}
    def unique(names):
        if not names or any(not isinstance(n,str) or not n for n in names):
            raise ValueError('Star source requires explicit named outputs')
        if len({n.casefold() for n in names})!=len(names):
            raise ValueError('Duplicate projected names cannot be deduplicated')
        return names
    def physical(source):
        if not isinstance(source.this,exp.Identifier):
            raise ValueError('Unsupported table function projection star')
        key=((source.catalog or default_database).casefold(),(source.db or 'dbo').casefold(),source.name.casefold())
        matches=[r for r in resources if tuple(r[k].casefold() for k in ('database','schema','table'))==key]
        if len(matches)!=1:raise ValueError('Star source is not uniquely captured')
        columns=matches[0]['columns'];ordinals=[c.get('ordinal_position') for c in columns]
        if any(type(o)is not int or o<1 for o in ordinals) or len(set(ordinals))!=len(ordinals):
            raise ValueError('Star expansion requires captured unique positive ordinals')
        return unique([c['name'] for c in sorted(columns,key=lambda c:c['ordinal_position'])])
    def source_names(source):
        if isinstance(source,exp.Table):return physical(source)
        if isinstance(source,Scope) and outputs.get(id(source)) is not None:
            return unique(outputs[id(source)])
        raise ValueError('Star source output cannot be determined')
    for scope in traverse_scope(tree):
        select=scope.expression
        if isinstance(select,exp.Values):
            names=list(scope.outer_columns)
            if not names or any(not isinstance(row,exp.Tuple) or len(row.expressions)!=len(names) for row in select.expressions):
                outputs[id(scope)]=None
            else:outputs[id(scope)]=unique(names)
            widths[id(scope)]=len(names) if outputs[id(scope)] is not None else None
            continue
        if isinstance(select,exp.SetOperation):
            branches=scope.union_scopes
            sizes=[widths.get(id(branch)) for branch in branches]
            names=None;width=None
            if len(sizes)==2 and all(size is not None for size in sizes):
                if sizes[0]!=sizes[1]:raise ValueError('Set operation projection widths differ')
                width=sizes[0];names=outputs.get(id(branches[0]))
                if scope.outer_columns:
                    if len(scope.outer_columns)!=width:raise ValueError('Explicit scope aliases do not match projection width')
                    names=unique(list(scope.outer_columns))
            outputs[id(scope)]=names;widths[id(scope)]=width
            continue
        if not isinstance(select,exp.Select):
            outputs[id(scope)]=None
            continue
        projections=[];expanded=False
        for projection in select.expressions:
            star=projection if isinstance(projection,exp.Star) else projection.this if isinstance(projection,exp.Column) and projection.is_star else None
            if star is None:
                projections.append(projection);continue
            expanded=True
            if any(star.args.values()) or isinstance(projection,exp.Column) and (projection.db or projection.catalog):
                raise ValueError('Projection star modifiers or multipart qualifiers unsupported')
            joins=select.args.get('joins') or []
            if any(j.args.get('using') or j.args.get('method') or j.args.get('kind') in {'SEMI','ANTI'} for j in joins):
                raise ValueError('Merged or hidden join star columns unsupported')
            try:sources=list(scope.selected_sources.items())
            except sqlglot.errors.SqlglotError as exc:raise ValueError('Ambiguous star source aliases') from exc
            qualifier=projection.table if isinstance(projection,exp.Column) else None
            if qualifier:
                sources=[pair for pair in sources if pair[0].casefold()==qualifier.casefold()]
                if len(sources)!=1:raise ValueError('Unknown projection star qualifier')
            if not sources:raise ValueError('Star requires captured or derived sources')
            for alias,(_,source) in sources:
                projections.extend(exp.column(name,table=alias,quoted=True) for name in source_names(source))
        if expanded:
            unique([p.alias_or_name for p in projections])
            select.set('expressions',projections)
        names=[p.alias_or_name for p in projections]
        # A source with unnamed expressions is unavailable only if a parent
        # actually requests its star; ordinary explicit queries still reach gate.
        names=names if names and all(names) else None
        if scope.outer_columns:
            if names is None or len(scope.outer_columns)!=len(names):
                raise ValueError('Explicit scope aliases do not match projection width')
            names=unique(list(scope.outer_columns))
        outputs[id(scope)]=names
        widths[id(scope)]=len(projections)
    return tree


def normalize_captured_projection(sql, catalog, refs):
    """Expand only from a whole live capture; never infer missing fields/order.

    This transforms syntax, not business meaning or authorization. The caller
    must still run every physical, read-only, parameter and output contract gate.
    """
    try:
        trees = sqlglot.parse(sql, read='tsql')
    except sqlglot.errors.SqlglotError as error:
        raise ValueError('invalid T-SQL projection syntax') from error
    if len(trees) != 1 or not isinstance(trees[0], exp.Select):
        raise ValueError('Projection normalization requires one SELECT')
    tree = trees[0]
    has_star = any(p.is_star for select in tree.find_all(exp.Select) for p in select.expressions)
    if not has_star:
        return sql
    if not isinstance(tree, exp.Select):
        raise ValueError('Projection normalization requires one SELECT')
    from report_agent.evidence.schema_scope import live_schema_contract, table_owner, TABLE_PREFIX, COLUMN_PREFIX
    selected = {r: catalog[r] for r in refs if r in catalog}
    if not live_schema_contract(selected, refs):
        raise ValueError('Projection star needs complete live schema capture')
    resources = []
    for ref in refs:
        if not ref.startswith(TABLE_PREFIX):
            continue
        name = sqlglot.to_table(ref[len(TABLE_PREFIX):], dialect='tsql')
        if name.catalog or name.db.casefold() != 'dbo':
            raise ValueError('Projection star exceeds supported physical namespace')
        columns = []
        for cr in refs:
            if cr.startswith(COLUMN_PREFIX) and table_owner(cr) == ref:
                row = selected[cr]
                columns.append({'name': row['name'], 'ordinal_position': row.get('ordinal_position')})
        resources.append({'database': '__captured_u9__', 'schema': name.db,
                          'table': name.name, 'columns': columns})
    return expand_simple_stars(tree, resources, '__captured_u9__').sql(dialect='tsql')
