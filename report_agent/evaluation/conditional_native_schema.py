"""Evaluator-only conditional authored interfaces, never execution receipts.

The finite proof says only that the sole output, if it occurs, has the declared
columns. It neither reads snapshots/credentials nor evaluates source expressions.
"""
import hashlib
import json
import re
from pathlib import Path

import sqlglot
from sqlglot import exp

from report_agent.ingestion.cpt import parse_cpt
from report_agent.ingestion.finereport_xml import parse_finereport_xml
from .native_batch_compile import compile_native_bound_batch
from .scratch_control import compile_control_program, _owned_exists, _table_key


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _read(path, digest=None):
    path=Path(path)
    if not path.is_absolute() or path.is_symlink() or not path.is_file() or path.stat().st_size>64*1024*1024:
        raise ValueError('Absolute regular bounded conditional-schema file required')
    raw=path.read_bytes()
    if digest is not None and _sha(raw)!=digest:
        raise ValueError('Conditional-schema fingerprint mismatch')
    return raw


def _json(value):
    return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode('utf8')


def _physical_type(column):
    physical=column.args['kind'].sql(dialect='tsql').lower().replace(' ','')
    if physical=='integer':physical='int'
    if physical in {'int','bigint','smallint','tinyint'}:family='integer'
    elif physical=='bit':family='boolean'
    elif physical=='date':family='date'
    elif re.fullmatch(r'datetime2\([0-7]\)',physical):family='datetime'
    else:
        numeric=re.fullmatch(r'(?:decimal|numeric)\(([0-9]+),([0-9]+)\)',physical)
        sized=re.fullmatch(r'(varchar|nvarchar|char|varbinary)\((max|[0-9]+)\)',physical)
        if numeric and 1<=int(numeric[1])<=38 and 0<=int(numeric[2])<=int(numeric[1]):
            family='decimal'
        elif sized and (sized[2]=='max' and sized[1]!='char' or sized[2]!='max'
                and 1<=int(sized[2])<=(4000 if sized[1]=='nvarchar' else 8000)):
            family='binary' if sized[1]=='varbinary' else 'text'
        else:raise ValueError('Conditional output physical/comparison type unsupported')
    # Check physical domains independently of parser acceptance and AST policy.
    return {'name':column.name,'type':family,'physical_type':physical}


def _blocks(nodes):
    result=[]
    for node in nodes:
        result.extend(_blocks(node.children) if node.kind=='block' else [node])
    return result


def _scalar_branch(nodes):
    """Flat, already compiler-validated local assignments or bare returns only."""
    for node in _blocks(nodes):
        if node.kind=='return':
            continue
        tree=sqlglot.parse_one(node.sql,read='tsql') if node.sql else None
        if node.kind=='set' and isinstance(tree,exp.Set) and len(tree.expressions)==1:
            assignment=tree.expressions[0].this
            if isinstance(assignment,exp.EQ) and isinstance(assignment.this,exp.Parameter):
                continue
        if node.kind=='select' and isinstance(tree,exp.Select) and tree.expressions and all(
                isinstance(p,exp.EQ) and isinstance(p.this,exp.Parameter) for p in tree.expressions):
            continue
        return False
    return True


def _columns(control, captures):
    nodes=_blocks(control['nodes'])
    creates=[(i,sqlglot.parse_one(n.sql,read='tsql')) for i,n in enumerate(nodes) if n.kind=='create']
    if len(creates)!=1:
        raise ValueError('One unconditional explicit output CREATE required')
    created_at,create=creates[0]
    if not isinstance(create.this,exp.Schema):raise ValueError('Explicit output column declarations required')
    target=_table_key(create.this.this)
    destination=control['bindings'].get(target,'')
    if not destination.startswith('work.'):
        raise ValueError('Output must be an owned table')
    columns=[_physical_type(c) for c in create.this.expressions]
    if not columns or len({c['name'].casefold() for c in columns})!=len(columns):
        raise ValueError('Unique ordered output columns required')
    names={c['name'].casefold() for c in columns}
    outputs=[];executions=[]
    for i,node in enumerate(nodes):
        if node.kind=='create':continue
        if node.kind=='if':
            children=_blocks(node.children)
            owned=_owned_exists(node.predicate,control['bindings'])
            if owned is not None:
                if (i>=created_at or owned!=destination or node.otherwise or len(children)!=1
                        or children[0].kind!='drop'
                        or _table_key(sqlglot.parse_one(children[0].sql,read='tsql').this)!=target):
                    raise ValueError('Only exact initial output-table cleanup supported')
            elif not children or not _scalar_branch(node.children) or not _scalar_branch(node.otherwise):
                raise ValueError('Only scalar assignments and returns in conditional branches supported')
        elif node.kind in {'declare','set','return'}:
            continue
        elif node.kind in {'exec','execute'}:
            if i<=created_at:raise ValueError('Output CREATE must dominate every INSERT')
            executions.append(node)
        elif node.kind=='select':
            tree=sqlglot.parse_one(node.sql,read='tsql')
            assignments=[isinstance(p,exp.EQ) and isinstance(p.this,exp.Parameter) for p in tree.expressions]
            if assignments and all(assignments):continue
            outputs.append((i,tree))
        else:
            raise ValueError('Unproved statement after or around output declaration')
    if len(outputs)!=1 or outputs[0][0]!=len(nodes)-1 or outputs[0][0]<=created_at:
        raise ValueError('Exactly one final unconditional output SELECT required')
    tree=outputs[0][1]
    if any(v for k,v in tree.args.items() if k not in {'expressions','from_','order'}):
        raise ValueError('Only ordered simple output-table star supported')
    tables=list(tree.find_all(exp.Table))
    if (len(tables)!=1 or _table_key(tables[0])!=target or len(tree.expressions)!=1
            or tree.args.get('from_') is None or tree.args['from_'].this is not tables[0]):
        raise ValueError('Output must read only the declared table')
    projection=tree.expressions[0]
    if isinstance(projection,exp.Column) and projection.is_star:
        if projection.db or projection.catalog or projection.table.casefold()!=tables[0].alias_or_name.casefold():
            raise ValueError('Output star qualifier differs from owned table')
    elif not isinstance(projection,exp.Star):
        raise ValueError('Only complete output-table star supported')
    if any(v for v in (projection.this.args.values() if isinstance(projection,exp.Column) else projection.args.values())):
        raise ValueError('Star modifiers are unsupported')
    by_statement={c['statement_sha256']:c for c in captures}
    for node in executions:
        capture=by_statement.get(_sha(node.sql.encode()))
        if capture is None:raise ValueError('Every dynamic INSERT requires a pinned guard')
        trees=sqlglot.parse(capture['text'],read='tsql')
        if len(trees)!=1 or not isinstance(trees[0],exp.Insert):
            raise ValueError('Captured body must only INSERT into output table')
        insert=trees[0]
        if (not isinstance(insert.this,exp.Schema) or _table_key(insert.this.this)!=target
                or not isinstance(insert.expression,exp.Select) or list(insert.find_all(exp.Returning))):
            raise ValueError('Captured INSERT requires explicit output-table columns and no OUTPUT')
        targets=insert.this.expressions
        if (not targets or any(not isinstance(c,exp.Identifier) for c in targets)
                or len({c.name.casefold() for c in targets})!=len(targets)
                or not {c.name.casefold() for c in targets}<=names):
            raise ValueError('Captured INSERT target columns must be unique declared columns')
    return columns


def derive_schema_evidence(native_job_path):
    """Derive an exact pinned conditional interface without executing any SQL."""
    try:
        path=Path(native_job_path).absolute();raw_job=_read(path);job=json.loads(raw_job)
        at=lambda value:(path.parent/value).absolute()
        cpt=at(job['source_cpt']);raw_cpt=_read(cpt,job['source_sha256'])
        parsed=parse_cpt(cpt)
        if parsed.sha256!=job['source_sha256']:raise ValueError('Original CPT changed')
        datasets=[d for d in parsed.datasets if d.name==job['dataset'] and d.kind=='sql']
        nodes=[n for n in parse_finereport_xml(raw_cpt).findall('./TableDataMap/TableData') if n.get('name')==job['dataset']]
        if len(datasets)!=1 or len(nodes)!=1:raise ValueError('Exactly one original SQL dataset required')
        captures_raw=_read(at(job['native_captures_file']),job['native_captures_sha256'])
        captures=json.loads(captures_raw);inputs=[s['table'] for s in job['snapshots']]
        if len(set(inputs))!=len(inputs):raise ValueError('Duplicate input table')
        kwargs={'parameters':job['parameters'],'input_tables':inputs,'object_bindings':job['object_bindings']}
        control=compile_control_program(datasets[0].query,**kwargs)
        compiled=compile_native_bound_batch(datasets[0].query,**kwargs,captures=captures,clock_context=job.get('clock_context'))
        columns=_columns(control,captures)
        # Pin both the entry script and the shared structural/compiler policy.
        here=Path(__file__).resolve();root=here.parents[2]
        implementations=[here,here.with_name('native_batch_compile.py'),here.with_name('scratch_control.py'),
            here.with_name('scratch_program.py'),here.with_name('scratch_snapshots.py'),
            here.with_name('registered_broker.py'),
            root/'scripts/replay_native_batch.py',root/'report_agent/ingestion/cpt.py',
            root/'report_agent/ingestion/finereport_xml.py',root/'report_agent/execution/function_policy.py',
            root/'report_agent/execution/registered_namespaces.py',root/'report_agent/execution/safety.py']
        return {'policy':'conditional_native_schema_v1','denominator_basis':'conditional_authored_interface',
            'native_job_file':str(path),'native_job_sha256':_sha(raw_job),
            'reference_cpt':str(cpt),'reference_sha':job['source_sha256'],'source_cpt_sha256':job['source_sha256'],
            'dataset':job['dataset'],'parameters':job['parameters'],
            'raw_query_sha256':_sha(nodes[0].findtext('Query','').encode()),
            'source_program_sha256':compiled['source_sha256'],'program_sha256':compiled['sql_sha256'],
            'parameters_sha256':compiled['parameters_sha256'],'bindings_sha256':compiled['bindings_sha256'],
            'captures_sha256':compiled['captures_sha256'],'captures_file_sha256':_sha(captures_raw),
            'clock_context_sha256':compiled['clock_context_sha256'],
            'implementation_sha256':{str(p):_sha(_read(p)) for p in implementations},
            'sqlglot_version':sqlglot.__version__,'columns':columns,
            'values_available':False,'execution_verified':False,'comparison_authorized':False}
    except (KeyError,TypeError,AttributeError,IndexError,sqlglot.errors.SqlglotError) as error:
        raise ValueError('Incomplete conditional native schema input') from error


def write_schema_evidence(native_job_path,destination):
    """Exclusively create a private proof; the result is only a pinned pointer."""
    proof=derive_schema_evidence(native_job_path);path=Path(destination).absolute()
    with path.open('xb') as stream:stream.write(_json(proof))
    path.chmod(0o600)
    return {'file':str(path),'sha256':_sha(_read(path))}


def verify_schema_evidence(record,*,reference_cpt,reference_sha,dataset,parameters):
    """Recompute proof from original inputs; never trust supplied column flags."""
    try:
        if not isinstance(record,dict) or set(record)!={'file','sha256'}:
            raise ValueError('Only a pinned conditional-schema pointer accepted')
        proof=json.loads(_read(record['file'],record['sha256']))
        current=derive_schema_evidence(proof['native_job_file'])
        if (_json(proof)!=_json(current) or current['reference_cpt']!=str(Path(reference_cpt).absolute())
                or current['reference_sha']!=reference_sha or current['dataset']!=dataset
                or _json(current['parameters'])!=_json(parameters)):
            raise ValueError('Conditional-schema proof differs from recomputed reference interface')
        return current
    except (KeyError,TypeError,AttributeError) as error:
        raise ValueError('Invalid conditional native schema evidence') from error
