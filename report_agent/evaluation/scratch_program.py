"""Closed static program policy for an already isolated evaluator job database.

This never executes SQL and never weakens the company read-only query gates.
The eventual runner must use the independently restricted job identity, not sa.
"""
import hashlib
import re
import sqlglot
from sqlglot import exp
from report_agent.execution.registered_namespaces import _FUNCTIONS,_STRUCTURAL_FUNCTIONS
from .scratch_snapshots import identifier


def validate_scratch_program(sql,*,input_tables):
    if not isinstance(sql,str) or not sql.strip() or len(sql.encode('utf8'))>256*1024:
        raise ValueError('Finite scratch program required')
    if not isinstance(input_tables,list) or not 1<=len(input_tables)<=50:
        raise ValueError('Explicit snapshot table allowlist required')
    for name in input_tables:identifier(name)
    inputs={name.casefold() for name in input_tables}
    if len(inputs)!=len(input_tables):raise ValueError('Duplicate snapshot table')
    try:trees=sqlglot.parse(sql,read='tsql')
    except sqlglot.errors.SqlglotError as error:raise ValueError('Invalid static scratch program') from error
    if not trees or len(trees)>100 or any(t is None for t in trees):raise ValueError('Invalid statement budget')
    result_count=0
    def table(value,write=False):
        if isinstance(value,exp.Schema):value=value.this
        if not isinstance(value,exp.Table) or not isinstance(value.this,exp.Identifier) or value.catalog:
            raise ValueError('Local explicit scratch table required')
        identifier(value.name)
        schema=value.db.casefold()
        if schema not in {'inputs','work'} or schema=='inputs' and (write or value.name.casefold() not in inputs):
            raise ValueError('Table outside declared inputs or owned work schema')
    for statement in trees:
        if not isinstance(statement,(exp.Select,exp.Create,exp.Insert,exp.Delete,exp.Update,exp.Drop)):
            raise ValueError('Unsupported scratch statement')
        for node in statement.walk():
            if isinstance(node,(exp.Command,exp.Parameter,exp.Placeholder,exp.With,exp.Returning,exp.Properties,exp.Aliases)):
                raise ValueError('Opaque execution, variables, output or unsupported properties')
            if node.args.get('options'):raise ValueError('Unsupported execution options')
        for source in statement.find_all(exp.Table):table(source)
        for function in statement.find_all(exp.Func):
            if type(function) in _STRUCTURAL_FUNCTIONS:continue
            name=function.name.upper() if isinstance(function,exp.Anonymous) else function.sql_name().upper()
            if name not in _FUNCTIONS or isinstance(function.parent,exp.Dot):
                raise ValueError('Unverified scratch function')
        if isinstance(statement,exp.Create):
            if statement.args.get('kind')!='TABLE' or not isinstance(statement.this,exp.Schema) or statement.expression is not None:
                raise ValueError('Only explicit work table creation supported')
            for column in statement.this.expressions:
                if not isinstance(column,exp.ColumnDef):raise ValueError('Unsupported table constraint')
                for constraint in column.args.get('constraints',[]):
                    if not isinstance(constraint.args.get('kind'),exp.NotNullColumnConstraint):
                        raise ValueError('Unsupported column constraint')
            table(statement.this,True)
        elif isinstance(statement,(exp.Insert,exp.Delete,exp.Update,exp.Drop)):
            if isinstance(statement,exp.Drop) and statement.args.get('kind')!='TABLE':
                raise ValueError('Only owned work tables may be dropped')
            if statement.args.get('tables') or statement.args.get('using'):
                raise ValueError('Unsupported multi-target mutation')
            table(statement.this,True)
        else:
            into=statement.args.get('into')
            if into is not None:table(into.this,True)
            else:result_count+=1
    if result_count!=1:raise ValueError('Exactly one explicit output SELECT required')
    return {'sql':sql,'program_sha256':hashlib.sha256(sql.encode('utf8')).hexdigest(),
        'statement_count':len(trees),'result_count':result_count,'input_tables':sorted(inputs),
        'sql_executed':False,'business_correctness_verified':False}


def execute_scratch_program(connection,sql,*,input_tables,database,port,user,max_rows,timeout):
    """Execute unchanged SQL only with an independently provisioned job identity.

    Caller owns transaction completion/rollback, connection closure and database
    cleanup. Native rows still require the evaluator's typed serialization.
    """
    plan=validate_scratch_program(sql,input_tables=input_tables)
    if (not isinstance(database,str) or not re.fullmatch(r'evoq_job_[a-f0-9]{6,32}',database)
            or not isinstance(user,str) or not re.fullmatch(r'job_[a-f0-9]{6,32}',user)
            or type(port) is not int or not 1024<=port<=65535):
        raise ValueError('Explicit scratch job database/user/port required')
    if type(max_rows) is not int or not 1<=max_rows<=5000 or type(timeout) is not int or not 1<=timeout<=120:
        raise ValueError('Finite result and timeout budget required')
    if connection.autocommit is not False:raise ValueError('Caller-owned rollback transaction required')
    connection.timeout=timeout;cursor=connection.cursor()
    identity=cursor.execute("SELECT DB_NAME(), CONVERT(nvarchar(128),CONNECTIONPROPERTY('local_net_address')), "
        "CONVERT(int,CONNECTIONPROPERTY('local_tcp_port')), IS_SRVROLEMEMBER('sysadmin'), IS_MEMBER('db_owner'), USER_NAME()").fetchone()
    if identity is None or tuple(identity)!=(database,'127.0.0.1',port,0,0,user):
        raise ValueError('Restricted local job identity mismatch')
    cursor.execute(sql);result=None
    while True:
        if cursor.description is not None:
            if result is not None:raise ValueError('Unexpected extra program output')
            names=[column[0] for column in cursor.description]
            if not names or any(not isinstance(n,str) or not n for n in names) or len({n.casefold() for n in names})!=len(names):
                raise ValueError('Unique explicit result names required')
            rows=list(cursor.fetchmany(max_rows+1))
            if len(rows)>max_rows:raise ValueError('Scratch result row budget exceeded; no truncated scoring')
            if any(len(row)!=len(names) for row in rows):raise ValueError('Invalid scratch result row width')
            result={'columns':names,'rows':rows,'complete':True,'truncated':False}
        if not cursor.nextset():break
    if result is None:raise ValueError('Program did not return its declared output')
    return {**result,'program_sha256':plan['program_sha256'],'sql_executed':True,
            'business_correctness_verified':False,'transaction_committed_by_runner':False}
