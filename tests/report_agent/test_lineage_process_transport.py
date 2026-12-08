import pickle
import os
import signal
import subprocess
import sys

import pytest

from report_agent.execution.tsql_ast import validate_tsql_ast, validate_tsql_ast_with_timeout


@pytest.mark.skipif(os.name != 'posix', reason='Regression uses an owned POSIX process group')
def test_large_spawn_request_from_stdin_rejects_without_blocking_startup():
    from pathlib import Path
    from report_agent.execution import tsql_ast as module
    script = '''
from report_agent.execution.tsql_ast import validate_tsql_ast_with_timeout
from report_agent.execution.safety import UnsafeQueryError
columns = ['field_' + 'x' * 100 + str(i) for i in range(4000)]
refs = ['schema:u9:table:dbo.t'] + ['schema:u9:column:dbo.t.' + c for c in columns]
try:
    validate_tsql_ast_with_timeout('SELECT TOP (1) t.' + columns[0] + ' FROM dbo.t t', refs,
                                   max_rows=1, timeout_seconds=1)
except UnsafeQueryError:
    print('stdin_validation_rejected_safely', flush=True)
else:
    raise AssertionError('Spawn cannot import this stdin main; validation must fail closed')
'''
    process = subprocess.Popen([sys.executable, '-'], stdin=subprocess.PIPE,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               text=True, start_new_session=True,
                               cwd=Path(module.__file__).resolve().parents[2])
    try:
        try:
            output, errors = process.communicate(script, timeout=12)
        except subprocess.TimeoutExpired:
            pytest.fail('Large request blocked spawn startup before the validation timeout')
        assert process.returncode == 0, errors
        assert 'stdin_validation_rejected_safely' in output
    finally:
        # Only the group created above belongs to this synthetic regression.
        # A failed-start resource tracker must not survive the outer test bound.
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.communicate(timeout=5)


def test_large_valid_lineage_is_drained_before_waiting_for_child_exit():
    table='t'*64
    columns=['field_'+'x'*80+str(i) for i in range(800)]
    refs=['schema:u9:table:dbo.'+table]+['schema:u9:column:dbo.'+table+'.'+c for c in columns]
    sql='SELECT TOP (1) '+', '.join('r.'+c for c in columns)+' FROM dbo.'+table+' r'
    expected=validate_tsql_ast(sql,refs,max_rows=1)
    assert len(pickle.dumps(expected))>128*1024
    actual=validate_tsql_ast_with_timeout(sql,refs,max_rows=1,timeout_seconds=5)
    assert actual==expected


@pytest.mark.parametrize('timeout',[0,-1,float('nan'),float('inf'),True])
def test_invalid_deadline_is_rejected_before_spawning(timeout):
    with pytest.raises(ValueError,match='positive'):
        validate_tsql_ast_with_timeout('SELECT TOP 1 1 AS n',(),timeout_seconds=timeout)


@pytest.mark.parametrize('stalled',[True,False])
def test_stalled_or_crashed_partial_result_is_not_read_or_accepted(monkeypatch,stalled):
    from pathlib import Path
    from types import SimpleNamespace
    from report_agent.execution import tsql_ast as module
    from report_agent.execution.safety import UnsafeQueryError
    class Process:
        def __init__(self,target,args):
            self.path=Path(args[0]);self.alive=stalled;self.exitcode=None if stalled else 1
            self.terminated=False;self.closed=False
        def start(self):self.path.write_text('{"status":"ok","value":')
        def join(self,*args):pass
        def is_alive(self):return self.alive
        def terminate(self):self.terminated=True;self.alive=False;self.exitcode=-15
        def close(self):self.closed=True
    holder=[]
    def create(**kwargs):
        p=Process(**kwargs);holder.append(p);return p
    monkeypatch.setattr(module.multiprocessing,'get_context',lambda _:SimpleNamespace(Process=create))
    with pytest.raises(UnsafeQueryError,match='timed out' if stalled else 'without a result'):
        module.validate_tsql_ast_with_timeout('SELECT TOP 1 1 AS n',(),timeout_seconds=.01)
    assert holder[0].closed and holder[0].terminated==stalled
    assert not holder[0].path.exists()


def test_request_spool_preserves_identifier_hypothesis_validation():
    from report_agent.domain.artifacts import IdentifierHypothesis
    hypothesis = IdentifierHypothesis('column', 'dbo.t.id', ('schema:u9:logical:record',),
        'dimension', 'medium', 'Frozen source clue.', 'Membership depends on this identifier.')
    sql = 'SELECT TOP (1) id FROM dbo.t'
    refs = ('schema:u9:table:dbo.t',)
    expected = validate_tsql_ast(sql, refs, identifier_hypotheses=(hypothesis,), max_rows=1)
    assert validate_tsql_ast_with_timeout(sql, refs, identifier_hypotheses=(hypothesis,),
        max_rows=1, timeout_seconds=5) == expected
