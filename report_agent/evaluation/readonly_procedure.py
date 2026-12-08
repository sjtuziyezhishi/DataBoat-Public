"""Non-executing evaluator expansion of a closed static SELECT procedure shape.

The caller must pin the independently captured module and original call hashes.
No EXEC, CREATE or module definition is sent to a company server. The resulting
SELECT still requires physical registration, function authorization and bounds.
"""
import hashlib,re
import sqlglot
from sqlglot import exp
from .registered_broker import _assignment_type


def compile_readonly_procedure(definition,call_sql,*,call_target):
    if any(not isinstance(s,str) or not s.strip() or len(s.encode())>256*1024 for s in [definition,call_sql]):
        raise ValueError('Finite captured definition and static call required')
    if (not isinstance(call_target,list) or len(call_target)!=4 or
            any(not isinstance(x,str) or not re.fullmatch(r'[^.\[\]\x00-\x1f]+',x) for x in call_target)):
        raise ValueError('Exact approved server/database/schema/procedure required')
    identifier=r'(?:\[(?:[^\]]|\]\])+\]|[A-Za-z_][A-Za-z0-9_]*)'
    match=re.fullmatch(r'\s*EXEC(?:UTE)?\s+('+identifier+r'(?:\s*\.\s*'+identifier+r'){3})\s+(.+?)\s*;?\s*',call_sql,re.I|re.S)
    if not match:raise ValueError('One static positional procedure call required')
    target=sqlglot.parse_one('SELECT TOP(1) x FROM '+match[1],read='tsql').args['from_'].this
    if [p.name.casefold() for p in target.parts]!=[p.casefold() for p in call_target]:
        raise ValueError('Procedure call differs from approved module')
    try:
        arguments=sqlglot.parse('SELECT '+match[2],read='tsql')
        trees=[t for t in sqlglot.parse(definition,read='tsql') if t is not None]
    except sqlglot.errors.SqlglotError as error:raise ValueError('Unsupported static procedure syntax') from error
    if len(arguments)!=1 or not isinstance(arguments[0],exp.Select):raise ValueError('Static scalar arguments required')
    values=arguments[0].expressions
    for value in values:
        if not isinstance(value,(exp.Literal,exp.National,exp.Null)) and not (isinstance(value,exp.Neg) and isinstance(value.this,exp.Literal) and not value.this.is_string):
            raise ValueError('Only literal positional procedure arguments supported')
    if any(v for k,v in arguments[0].args.items() if k!='expressions'):
        raise ValueError('Scalar argument list cannot contain clauses')
    if (len(trees)!=3 or not isinstance(trees[0],exp.Create) or not isinstance(trees[1],exp.Select)
            or not isinstance(trees[2],exp.Command) or trees[2].this.upper()!='END' or trees[2].expression is not None):
        raise ValueError('Only BEGIN NOCOUNT SELECT END procedure supported')
    create,query,_=trees
    if (create.args.get('kind')!='PROCEDURE' or create.args.get('begin') is not True
            or not isinstance(create.this,exp.UserDefinedFunction) or not isinstance(create.expression,exp.Set)
            or create.expression.sql(dialect='tsql').upper()!='SET NOCOUNT ON'
            or any(v for k,v in create.args.items() if k not in {'this','kind','begin','expression'})):
        raise ValueError('Unsupported procedure header or side-effect prefix')
    module=create.this.this
    if not isinstance(module,exp.Table) or [p.name.casefold() for p in module.parts]!=[p.casefold() for p in call_target[2:]]:
        raise ValueError('Captured procedure identity mismatch')
    declared=create.this.expressions
    if not 1<=len(declared)<=32 or len(values)>len(declared):raise ValueError('Invalid positional argument count')
    bindings={}
    for index,param in enumerate(declared):
        if (not isinstance(param,exp.ColumnDef) or not isinstance(param.this,exp.Parameter)
                or param.args.get('constraints') or set(param.args)-{'this','kind','constraints','default'}):
            raise ValueError('Only scalar input parameters supported')
        name=param.this.name.casefold()
        if name in bindings:raise ValueError('Duplicate procedure parameter')
        value=values[index] if index<len(values) else param.args.get('default')
        if not isinstance(value,(exp.Literal,exp.National,exp.Null)) and not (isinstance(value,exp.Neg) and isinstance(value.this,exp.Literal) and not value.this.is_string):
            raise ValueError('Missing or nonliteral procedure argument')
        bindings[name]=exp.Cast(this=value.copy(),to=_assignment_type(param.args.get('kind')))
    if any(type(n).__name__ in {'Into','Insert','Update','Delete','Merge','Create','Drop','Alter','Command','Execute','Set','Transaction','Commit','Rollback'} for n in query.walk()):
        raise ValueError('Only SELECT procedure body supported')
    for selection in query.find_all(exp.Select):
        if any(isinstance(projection,exp.EQ) and isinstance(projection.this,exp.Parameter) for projection in selection.expressions):
            raise ValueError('SELECT variable assignment is not a result projection')
    for option in query.args.get('options',[]):
        value=option.expression
        if (not isinstance(option,exp.QueryOption) or not isinstance(option.this,exp.Var) or option.this.name.upper()!='MAXRECURSION'
                or not isinstance(value,exp.Literal) or not value.is_int or not 0<=int(value.this)<=32767):
            raise ValueError('Unsupported procedure query option')
    def bind(node):
        if isinstance(node,exp.Parameter):
            if node.name.casefold() not in bindings:raise ValueError('Undeclared procedure variable')
            return bindings[node.name.casefold()].copy()
        return node
    query=query.transform(bind)
    return {'sql':query.sql(dialect='tsql',comments=False),'module_database':call_target[1],
            'definition_sha256':hashlib.sha256(definition.encode('utf-16-le')).hexdigest(),
            'call_sha256':hashlib.sha256(call_sql.encode()).hexdigest(),'compiler_policy':'static-positional-select-procedure-v1',
            'definition_executed':False,'requires_registered_readonly_gate':True,'business_correctness_verified':False}


def expand_captured_reference_procedure(record, call_sql, *, execution_database):
    """Validate a pinned fixed module-metadata receipt, then compile SELECT only."""
    import json
    from pathlib import Path
    if not isinstance(record,dict):raise ValueError('Explicit reference procedure record required')
    target=record.get('call_target')
    if (not isinstance(target,list) or len(target)!=4 or
            any(not isinstance(x,str) or not x for x in target)):
        raise ValueError('Exact approved server/database/schema/procedure required')
    filename=record.get('capture_file')
    if not isinstance(filename,str) or not Path(filename).is_absolute():
        raise ValueError('Absolute module capture file required')
    path=Path(filename)
    if path.stat().st_size>2*1024*1024:raise ValueError('Module capture byte budget exceeded')
    raw=path.read_bytes()
    digest=hashlib.sha256(raw).hexdigest()
    if digest!=record.get('capture_sha256'):raise ValueError('Module capture fingerprint mismatch')
    capture=json.loads(raw.decode('utf-8-sig'))
    if (not isinstance(capture,dict) or capture.get('state')!='measured' or capture.get('object_type')!='P'
            or capture.get('definition_executed') is not False or capture.get('database_modified') is not False):
        raise ValueError('Measured unexecuted procedure capture required')
    if [capture.get(k) for k in ('database','schema','name')]!=target[1:]:
        raise ValueError('Module capture identity mismatch')
    identity=capture.get('identity')
    if not isinstance(identity,dict) or identity.get('connected') is not True or identity.get('database')!=target[1]:
        raise ValueError('Module capture database identity mismatch')
    if not isinstance(execution_database,str) or execution_database.casefold()!=target[1].casefold():
        raise ValueError('Procedure expansion requires execution in captured module database')
    definition=capture.get('definition')
    if not isinstance(definition,str):raise ValueError('Captured module definition required')
    encoded=definition.encode('utf-16-le')
    if (not encoded or len(encoded)>256*1024 or type(capture.get('definition_bytes')) is not int
            or len(encoded)!=capture['definition_bytes']
            or hashlib.sha256(encoded).hexdigest()!=capture.get('definition_sha256')):
        raise ValueError('Module definition fingerprint or UTF16 length mismatch')
    plan=compile_readonly_procedure(definition,call_sql,call_target=target)
    return {**plan,'capture_file':filename,'capture_sha256':digest,'call_target':list(target),
        'compiled_select_sha256':hashlib.sha256(plan['sql'].encode()).hexdigest(),
        'source_equivalence_verified':False}
