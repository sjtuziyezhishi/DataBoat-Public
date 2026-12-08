"""Confined evaluator replay of the closed scratch_control source grammar.

Only a separately provisioned restricted scratch_job connection is accepted.
Variables and unordered SELECT assignments are evaluated by SQL Server, not a
Python SQL emulator. Dynamic text is captured, mapped to pinned snapshots/work
objects and fully gated before its single INSERT SELECT is executed.
"""
from datetime import datetime, timedelta
import hashlib
import json
import re
import time

import sqlglot
from sqlglot import exp

from report_agent.execution.projection import expand_simple_stars
from report_agent.execution.registered_namespaces import RegisteredNamespaceCatalog, validate_registered_read_only_sql
from .scratch_control import compile_control_program, _table_key, _owned_exists, _variable
from .scratch_program import validate_scratch_program
from .scratch_snapshots import compile_snapshot, column_identifier


def _context(raw, expected_sha256):
    if not isinstance(raw, bytes) or hashlib.sha256(raw).hexdigest() != expected_sha256:
        raise ValueError('Pinned source context required')
    packet = json.loads(raw)
    if packet.get('state') != 'measured' or packet.get('database_modified') is not False:
        raise ValueError('Measured read-only source context required')
    ctx = packet['context']
    for key in ('database_collation', 'tempdb_collation'):
        if not isinstance(ctx[key], str) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,127}', ctx[key]):
            raise ValueError('Invalid source collation')
    # Current work DDL reproduces source tempdb text defaults only when both
    # captured defaults agree. A differing source requires explicit type work.
    if ctx['database_collation'] != ctx['tempdb_collation']:
        raise ValueError('Different source/tempdb collations require explicit work-column support')
    local = ctx['local_datetime']
    if not isinstance(local, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,3})?', local):
        raise ValueError('Exact captured source GETDATE required')
    stamp = datetime.fromisoformat(local)
    if type(ctx['date_first']) is not int or not 1 <= ctx['date_first'] <= 7:
        raise ValueError('Captured source DATEFIRST required')
    if not isinstance(ctx['session_language'], str) or not ctx['session_language'] or len(ctx['session_language']) > 128:
        raise ValueError('Captured source language required')
    return packet, ctx, stamp


class ScratchReplayError(RuntimeError):
    def __init__(self,receipt):
        self.receipt=receipt
        super().__init__('Isolated scratch programme failed; inspect private replay receipt')


def _session_options(raw, expected_sha256, source_packet):
    if raw is None and expected_sha256 is None:return None
    if not isinstance(raw,bytes) or hashlib.sha256(raw).hexdigest()!=expected_sha256:
        raise ValueError('Pinned source session options required')
    packet=json.loads(raw)
    if packet.get('state')!='measured' or packet.get('database_modified') is not False:
        raise ValueError('Measured readonly session options required')
    for key in ('database','profile_id','identity_mode'):
        if not source_packet['identity'].get(key) or packet['identity'].get(key)!=source_packet['identity'][key]:
            raise ValueError('Source session options identity differs')
    context=packet['context']
    if (context.get('database_name')!=source_packet['context'].get('database_name')
            or not context.get('endpoint') or context['endpoint']!=source_packet['context'].get('endpoint')):
        raise ValueError('Source session options endpoint differs')
    if context.get('date_format') not in {'mdy','dmy','ymd','ydm','myd','dym'}:
        raise ValueError('Invalid captured source DATEFORMAT')
    for key in ('ansi_nulls','ansi_padding','ansi_warnings','arithabort','concat_null_yields_null','numeric_roundabort','quoted_identifier'):
        if type(context.get(key)) is not int or context[key] not in (0,1):
            raise ValueError('Invalid captured source SET option')
    if 'arithignore' in context and (type(context['arithignore']) is not int or context['arithignore'] not in (0,1)):
        raise ValueError('Invalid captured source ARITHIGNORE')
    return context


class _Replay:
    def __init__(self, job, plan, snapshots, context, clock, *, max_rows, timeout):
        self.job, self.plan, self.context, self.clock = job, plan, context, clock
        self.connection = job['connection'];self.cursor = self.connection.cursor()
        self.max_rows, self.timeout = max_rows, timeout
        self.values = {name: None for name in plan['variables']}
        self.tables = {};self.owned = set();self.trace = [];self.outputs = []
        self.start = time.monotonic();self.stopped = False;self.session_options=None
        for snapshot in snapshots:
            checked = compile_snapshot(snapshot['raw'], expected_sha256=snapshot['source_sha256'],
                                       source_id=snapshot['source_id'], context=snapshot['context'],
                                       table=snapshot['table'], max_rows=snapshot['max_rows'])
            packet = json.loads(checked['raw'])
            self.tables[('inputs', checked['table'].casefold())] = {'name': checked['table'], 'columns': packet['columns'], 'row_count': len(packet['rows'])}
        if set(job['input_tables']) != {p['table'] for p in snapshots}:
            raise ValueError('Loaded scratch input allowlist does not match pinned snapshots')
        loaded = {p['source_sha256'] for p in job['snapshots']}
        if loaded != {p['source_sha256'] for p in snapshots}:
            raise ValueError('Scratch job snapshot receipts do not match pinned inputs')

    def check_identity(self):
        db, user, port = self.job['database'], self.job['user'], self.job['port']
        if (not isinstance(db, str) or not re.fullmatch(r'evoq_job_[a-f0-9]{6,32}', db)
                or not isinstance(user, str) or not re.fullmatch(r'job_[a-f0-9]{6,32}', user)
                or type(port) is not int or not 1024 <= port <= 65535
                or self.connection.autocommit is not False):
            raise ValueError('Restricted caller-owned scratch transaction required')
        self.connection.timeout = self.timeout
        identity = self.cursor.execute("SELECT DB_NAME(), CONVERT(nvarchar(128),CONNECTIONPROPERTY('local_net_address')), "
            "CONVERT(int,CONNECTIONPROPERTY('local_tcp_port')), IS_SRVROLEMEMBER('sysadmin'), IS_MEMBER('db_owner'), USER_NAME()").fetchone()
        if identity is None or tuple(identity) != (db, '127.0.0.1', port, 0, 0, user):
            raise ValueError('Restricted local scratch identity mismatch')
        actual = self.cursor.execute("SELECT CONVERT(nvarchar(128),DATABASEPROPERTYEX(DB_NAME(),'Collation'))").fetchone()
        if actual is None or tuple(actual) != (self.context['database_collation'],):
            raise ValueError('Scratch default collation differs from captured source')
        language = self.context['session_language'].replace("'", "''")
        self.cursor.execute("SET LANGUAGE N'" + language + "'; SET DATEFIRST " + str(self.context['date_first']) + '; SET NOCOUNT ON')
        if self.session_options is not None:
            self.cursor.execute('SET DATEFORMAT '+self.session_options['date_format'])
            for key in ('ansi_nulls','ansi_padding','ansi_warnings','arithabort','concat_null_yields_null','numeric_roundabort','quoted_identifier'):
                self.cursor.execute('SET '+key.upper()+(' ON' if self.session_options[key] else ' OFF'))
            if 'arithignore' in self.session_options:
                self.cursor.execute('SET ARITHIGNORE'+(' ON' if self.session_options['arithignore'] else ' OFF'))

    def map_tree(self, tree):
        tree = tree.copy()
        if any(any(n.args.get(k) for k in ('options','for_','hint','hints','locks')) for n in tree.walk()):
            raise ValueError('Unsupported concrete execution hints or options')
        for function in tree.find_all(exp.Func):
            name=function.name.upper() if isinstance(function,exp.Anonymous) else function.sql_name().upper()
            if name in {'DB_NAME','CONNECTIONPROPERTY'}:
                raise ValueError('Concrete identity functions are not source-context replay')
        for table in tree.find_all(exp.Table):
            destination = self.plan['bindings'].get(_table_key(table))
            if destination is None:
                raise ValueError('Concrete SQL references an unbound source object')
            schema, name = destination.split('.')
            table.set('catalog', None);table.set('db', exp.to_identifier(schema));table.set('this', exp.to_identifier(name))
        # Replay GETDATE against the measured source clock, with elapsed runtime
        # progression. This is an explicit recorded scenario, never host UTC or
        # a claim of a transactionally frozen source database.
        elapsed = time.monotonic() - self.start
        stamp = (self.clock + timedelta(seconds=elapsed)).isoformat(timespec='milliseconds')
        replacement = sqlglot.parse_one("SELECT CONVERT(datetime,N'" + stamp + "',126)", read='tsql').expressions[0]
        return tree.transform(lambda node: replacement.copy() if isinstance(node, exp.CurrentTimestamp) else node)

    def gate_select(self, tree):
        """Validate a copy using complete snapshot/work column closure."""
        validation = tree.copy();resources = [];table_count = 1
        for (schema, key), table in self.tables.items():
            resources.append({'database': 'snapshot', 'schema': 'dbo', 'table': schema + '__' + key,
                'columns': [{'name': c['name'], 'type': c['sql_type'], 'ordinal_position': i} for i,c in enumerate(table['columns'],1)],
                'source_sha256': self.plan['source_sha256'], 'provenance': 'pinned complete scratch snapshot/work schema'})
        for table in validation.find_all(exp.Table):
            key = (table.db.casefold(), table.name.casefold())
            if table.catalog or key not in self.tables: raise ValueError('Concrete query references unknown scratch input/work object')
            table_count *= max(1, self.tables[key]['row_count'])
            if table_count > 100000: raise ValueError('Snapshot intermediate row bound exceeds unchanged budget')
            if not table.alias: table.set('alias', exp.TableAlias(this=table.this.copy()))
            table.set('this', exp.to_identifier(key[0] + '__' + key[1]));table.set('db', exp.to_identifier('dbo'))
        def scalar(node):
            if isinstance(node, exp.Parameter):
                name = _variable(node)
                if name not in self.plan['variables']: raise ValueError('Undeclared concrete scalar')
                return exp.Cast(this=exp.Null(), to=sqlglot.parse_one('CAST(NULL AS ' + self.plan['variables'][name] + ')', read='tsql').args['to'])
            return node
        validation = validation.transform(scalar)
        assignments = [isinstance(p, exp.EQ) and isinstance(p.this, exp.Parameter) for p in tree.expressions]
        if all(assignments) and assignments:
            validation.set('expressions', [exp.alias_(scalar_projection.expression.copy().transform(scalar), 'assignment_' + str(i)) for i, scalar_projection in enumerate(tree.expressions)])
        # These are non-executed validation copies of data expressions. The
        # conservative shared regex gate otherwise mistakes a string containing
        # 'INSERT' for a command. Concrete dynamic text still receives its own
        # structural mutation + full field gate before any execution.
        validation = validation.transform(lambda n: exp.Literal.string('') if isinstance(n,exp.Literal) and n.is_string else exp.National(this='') if isinstance(n,exp.National) else n)
        validation = expand_simple_stars(validation, resources, 'snapshot')
        # This TOP belongs only to the validation copy. Executed assignments
        # retain their original unlimited semantics over the complete snapshots.
        validation.set('limit', exp.Limit(expression=exp.Literal.number(100000)))
        catalog = RegisteredNamespaceCatalog(resources)
        validate_registered_read_only_sql(validation.sql(dialect='tsql'), 100000, catalog, default_database='snapshot')

    def declarations(self):
        sql = [];params = []
        for name, kind in self.plan['variables'].items():
            sql.append('DECLARE ' + name + ' ' + kind + '=CONVERT(' + kind + ',?)')
            params.append(self.values[name])
        return ';'.join(sql) + ';', params

    def run_sql(self, sql, *, variables=False, result=False):
        prefix, parameters = self.declarations()
        if variables:
            expressions = [('CONVERT(varbinary(max),' + name + ')' if kind.startswith('VARCHAR(') else name) + ' AS v' + str(i)
                           for i, (name, kind) in enumerate(self.plan['variables'].items())]
            sql += '; SELECT ' + ','.join(expressions)
        self.cursor.execute(prefix + sql, *parameters)
        packets = []
        while True:
            if self.cursor.description is not None:
                names = [c[0] for c in self.cursor.description]
                rows = list(self.cursor.fetchmany(self.max_rows + 1))
                if len(rows) > self.max_rows: raise ValueError('Scratch output budget exceeded; no truncated scoring')
                metadata=[{'name':c[0],'python_type':getattr(c[1],'__module__','')+'.'+getattr(c[1],'__name__',str(c[1])),
                           'display_size':c[2],'internal_size':c[3],'precision':c[4],'scale':c[5],'null_ok':c[6]} for c in self.cursor.description]
                packets.append((names,rows,metadata))
            if not self.cursor.nextset(): break
        if variables:
            if len(packets) != 1 or len(packets[0][1]) != 1 or len(packets[0][0]) != len(self.values):
                raise ValueError('Unexpected variable-state capture result')
            self.values = dict(zip(self.values, packets[0][1][0]))
        elif result:
            if len(packets) != 1: raise ValueError('Exactly one concrete result required')
            names, rows, metadata = packets[0]
            if not names or any(not n for n in names) or len({n.casefold() for n in names}) != len(names):
                raise ValueError('Unique complete result field names required')
            self.outputs.append({'columns':names,'rows':rows,'native_column_metadata':metadata,'executed_output_select':sql,'executed_output_select_sha256':hashlib.sha256(sql.encode()).hexdigest(),'exact_row_count':len(rows),'complete':True,'truncated':False})
        elif packets: raise ValueError('Unexpected concrete programme output')
        return packets

    def static_mutation(self, tree):
        sql = tree.sql(dialect='tsql')
        validate_scratch_program(sql + ';SELECT 1 AS control_sentinel;', input_tables=self.job['input_tables'])
        if isinstance(tree, exp.Insert):
            if not isinstance(tree.expression, exp.Select): raise ValueError('Only concrete INSERT SELECT supported')
            self.gate_select(tree.expression)
            key = (tree.this.db.casefold(), tree.this.name.casefold()) if isinstance(tree.this, exp.Table) else (tree.this.this.db.casefold(), tree.this.this.name.casefold())
            if key[0] != 'work' or key not in self.tables: raise ValueError('Concrete insertion target is not an owned created work table')
        self.run_sql(sql)
        target = tree.this.this if isinstance(tree.this, exp.Schema) else tree.this
        key = (target.db.casefold(), target.name.casefold())
        if isinstance(tree, exp.Create):
            columns = []
            for column in tree.this.expressions:
                kind = column.args['kind'].sql(dialect='tsql').lower()
                if kind == 'integer': kind = 'int'
                columns.append({'name': column.name, 'sql_type': kind, 'nullable': not any(isinstance(c.args.get('kind'),exp.NotNullColumnConstraint) for c in column.args.get('constraints',[]))})
            self.tables[key] = {'name': target.name, 'columns': columns, 'row_count': 0};self.owned.add('.'.join(key))
        elif isinstance(tree, exp.Drop):
            self.tables.pop(key, None);self.owned.discard('.'.join(key))
        elif isinstance(tree, exp.Insert):
            # The write has no variable or dynamic SQL left. Count only owned
            # local work rows to keep subsequent output/field validation finite.
            row = self.cursor.execute('SELECT COUNT_BIG(*) FROM work.[' + target.name + ']').fetchone()
            self.tables[key]['row_count'] = row[0]
            if row[0] > self.max_rows: raise ValueError('Owned work result exceeds budget')

    def walk(self, nodes):
        for node in nodes:
            if self.stopped: return
            if time.monotonic() - self.start > self.timeout: raise TimeoutError('Finite scratch programme runtime exceeded')
            event = {'kind': node.kind, 'source_statement_sha256': hashlib.sha256((node.sql or node.predicate).encode()).hexdigest()}
            self.trace.append(event)
            if node.kind == 'block': self.walk(node.children)
            elif node.kind == 'if':
                owned = _owned_exists(node.predicate, self.plan['bindings'])
                if owned is not None: take = owned.casefold() in self.owned
                else:
                    tree = self.map_tree(sqlglot.parse_one('SELECT CASE WHEN (' + node.predicate + ') THEN 1 ELSE 0 END AS proceed', read='tsql'))
                    self.gate_select(tree)
                    prefix, params = self.declarations()
                    row = self.cursor.execute(prefix + tree.sql(dialect='tsql'), *params).fetchone()
                    take = tuple(row) == (1,)
                    while self.cursor.nextset(): pass
                event['branch_taken'] = bool(take);self.walk(node.children if take else node.otherwise)
            elif node.kind == 'return': self.stopped = True
            elif node.kind == 'declare': continue
            elif node.kind in {'exec','execute'}:
                name = re.fullmatch(r'EXEC(?:UTE)?\s*\(\s*(@[A-Za-z_][A-Za-z0-9_]*)\s*\)', node.sql, re.I)[1].casefold()
                dynamic = self.values[name]
                if isinstance(dynamic,bytes):
                    prefix,params=self.declarations()
                    row=self.cursor.execute(prefix+'SELECT CONVERT(nvarchar(max),'+name+') AS captured_sql',*params).fetchone()
                    dynamic=row[0] if row is not None else None
                    while self.cursor.nextset():pass
                if not isinstance(dynamic, str) or not dynamic.strip() or len(dynamic.encode('utf8')) > 256 * 1024:
                    raise ValueError('Concrete nonempty Unicode dynamic SQL capture required')
                trees = sqlglot.parse(dynamic, read='tsql')
                if len(trees) != 1 or not isinstance(trees[0], exp.Insert):
                    raise ValueError('Only one captured INSERT SELECT may execute dynamically')
                tree = self.map_tree(trees[0])
                # Preserve both the concrete data-derived text and deterministic
                # snapshot binding separately in private evaluator receipts.
                event.update(captured_sql=dynamic, captured_sql_sha256=hashlib.sha256(dynamic.encode()).hexdigest(),
                             bound_sql=tree.sql(dialect='tsql'),bound_sql_sha256=hashlib.sha256(tree.sql(dialect='tsql').encode()).hexdigest(), source_order_semantics_verified=False)
                self.static_mutation(tree)
            else:
                if re.fullmatch(r'SET\s+NOCOUNT\s+ON', node.sql, re.I): continue
                tree = self.map_tree(sqlglot.parse_one(node.sql, read='tsql'))
                if isinstance(tree, (exp.Create, exp.Drop)): self.static_mutation(tree)
                elif isinstance(tree, exp.Set):
                    assignment = tree.expressions[0].this
                    self.gate_select(exp.Select(expressions=[assignment.copy()]))
                    self.run_sql(tree.sql(dialect='tsql'), variables=True)
                elif isinstance(tree, exp.Select):
                    self.gate_select(tree)
                    assignments = [isinstance(p, exp.EQ) and isinstance(p.this, exp.Parameter) for p in tree.expressions]
                    self.run_sql(tree.sql(dialect='tsql'), variables=bool(assignments and all(assignments)), result=not any(assignments))
                else: raise ValueError('Unsupported runtime source node')


def execute_control_program(job, source, *, parameters, object_bindings, snapshots,
                            source_context_raw, source_context_sha256, max_rows=2000, timeout=120,
                            source_options_raw=None,source_options_sha256=None):
    """Replay only on an independent restricted job; caller owns cleanup/rollback.

    Clock mode is explicitly anchored_source_clock_with_elapsed_runtime. Results
    do not claim company programme execution, stable source data, deterministic
    unordered variable assignment or source-equivalence/business approval.
    """
    if type(max_rows) is not int or not 1 <= max_rows <= 5000 or type(timeout) is not int or not 1 <= timeout <= 120:
        raise ValueError('Finite scratch control budgets required')
    packet, context, clock = _context(source_context_raw, source_context_sha256)
    plan = compile_control_program(source, parameters=parameters, input_tables=job['input_tables'], object_bindings=object_bindings)
    for snapshot in snapshots:
        origin = snapshot['context'].get('local_context', snapshot['context']).get('identity', {})
        if any(not origin.get(k) or origin[k] != packet['identity'].get(k) for k in ('database','profile_id','identity_mode')):
            raise ValueError('Snapshot source identity differs from pinned source context')
    runtime = _Replay(job, plan, snapshots, context, clock, max_rows=max_rows, timeout=timeout)
    runtime.session_options=_session_options(source_options_raw,source_options_sha256,packet)
    try:
        runtime.check_identity();runtime.walk(plan['nodes'])
    except Exception as error:
        # No company connector or credential exists in this runtime. Detailed
        # local SQL diagnostics belong only in the private evaluator receipt.
        receipt={'state':'scratch_replay_failed','error_type':type(error).__name__,
                 'private_local_sql_diagnostic':str(error)[:8000], 'trace':runtime.trace,
                 'source_sha256':plan['source_sha256'],'source_context_sha256':source_context_sha256,
                 'source_options_sha256':source_options_sha256,'company_program_executed':False,
                 'scratch_program_executed':bool(runtime.trace),'scratch_database':job['database'],'scratch_user':job['user'],
                 'source_equivalence_verified':False,'business_correctness_verified':False}
        raise ScratchReplayError(receipt) from error
    if len(runtime.outputs) > 1: raise ValueError('Multiple source outputs are outside the replay contract')
    return {'state': 'returned_without_result' if runtime.stopped and not runtime.outputs else 'source_program_replayed',
            'outputs': runtime.outputs, 'trace': runtime.trace, 'source_sha256': plan['source_sha256'],
            'source_context_sha256': source_context_sha256, 'source_options_sha256':source_options_sha256,
            'source_native_session_options_observed':runtime.session_options is not None,
            'original_finereport_session_equivalence_verified':False,
            'clock_mode': 'anchored_source_clock_with_elapsed_runtime',
            'source_order_semantics_verified': False, 'source_data_snapshot_consistency_verified': False,
            'source_session_options_verified': False,
            'unverified_source_session_options': ([] if 'arithignore' in runtime.session_options else ['ARITHIGNORE']) if runtime.session_options is not None else ['DATEFORMAT','ANSI_NULLS','CONCAT_NULL_YIELDS_NULL','ANSI_WARNINGS','ARITHABORT','ARITHIGNORE','NUMERIC_ROUNDABORT','QUOTED_IDENTIFIER','ANSI_PADDING'],
            'source_equivalence_verified': False, 'business_correctness_verified': False,
            'company_program_executed': False, 'scratch_program_executed': True}
