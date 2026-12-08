import pytest

from report_agent.evaluation.native_batch_execute import execute_native_bound_batch


IDENTITY = ('evoq_job_abcdef', '127.0.0.1', 15441, 0, 0, 'job_abcdef')


class Connection:
    autocommit = False
    timeout = 0

    def __init__(self, outputs, identity=IDENTITY):
        self.outputs, self.identity = outputs, identity
        self.calls = []
        self.index = -1

    def cursor(self):
        return self

    def execute(self, sql):
        self.calls.append(sql)
        if len(self.calls) == 2:
            self.index = 0
        return self

    def fetchone(self):
        return self.identity

    @property
    def description(self):
        return None if self.index < 0 else self.outputs[self.index][0]

    def fetchmany(self, n):
        return self.outputs[self.index][1][:n]

    def nextset(self):
        self.index += 1
        return self.index < len(self.outputs)


META = [('id', int, None, 4, 10, 0, False)]


def run(connection, **overrides):
    kwargs = dict(parameters={}, input_tables=['source'],
        object_bindings={'dbo.source': 'inputs.source'}, captures=[],
        database=IDENTITY[0], user=IDENTITY[5], port=IDENTITY[2], max_rows=3, timeout=10)
    kwargs.update(overrides)
    return execute_native_bound_batch(connection, 'SELECT id FROM dbo.source', **kwargs)


def test_native_executor_consumes_rowcounts_and_keeps_typed_rows():
    connection = Connection([(None, []), (META, [(1,), (2,)]), (None, [])])
    result = run(connection)
    assert result['rows'] == [(1,), (2,)]
    assert result['complete'] is True and result['truncated'] is False
    assert result['native_column_metadata'][0]['precision'] == 10
    assert result['native_batch_executed'] is True
    assert result['comparison_authorized'] is False
    assert result['source_equivalence_verified'] is False
    assert connection.calls[1] == 'SELECT id FROM inputs.source AS [source];'
    assert connection.timeout == 10


@pytest.mark.parametrize('outputs,reason', [
    ([(None, [])], 'return'),
    ([(META, [(1,)]), (META, [(2,)])], 'extra'),
    ([(META, [(1,), (2,), (3,), (4,)])], 'budget'),
    ([(META, [(1, 2)])], 'width'),
    ([([('', int, None, 4, 10, 0, False)], [(1,)])], 'names'),
])
def test_unusable_native_results_never_receive_complete_receipts(outputs, reason):
    with pytest.raises(ValueError, match=reason):
        run(Connection(outputs))


@pytest.mark.parametrize('index,value', [(0, 'master'), (1, '192.0.2.1'),
    (2, 1433), (3, 1), (4, 1), (5, 'sa')])
def test_native_execution_rejects_wrong_physical_identity(index, value):
    identity = list(IDENTITY)
    identity[index] = value
    connection = Connection([(META, [(1,)])], tuple(identity))
    with pytest.raises(ValueError, match='identity'):
        run(connection)
    assert len(connection.calls) == 1


@pytest.mark.parametrize('overrides', [{'database': 'master'}, {'max_rows': 0},
    {'timeout': 121}, {'max_rows': True}, {'port': True}])
def test_invalid_native_contract_is_rejected_before_connection_use(overrides):
    connection = Connection([(META, [(1,)])])
    with pytest.raises(ValueError):
        run(connection, **overrides)
    assert connection.calls == []


def test_native_execution_never_accepts_autocommit():
    connection = Connection([(META, [(1,)])])
    connection.autocommit = True
    with pytest.raises(ValueError, match='transaction'):
        run(connection)
    assert connection.calls == []


def test_late_native_error_after_output_never_returns_a_complete_receipt():
    class LateGuardError(Connection):
        def nextset(self):
            if self.index == 1:
                raise RuntimeError('synthetic late native guard failure')
            return super().nextset()

    connection = LateGuardError([(None, []), (META, [(1,)])])
    with pytest.raises(RuntimeError, match='late native guard'):
        run(connection)


def test_native_fetch_failure_never_returns_a_complete_receipt():
    class BrokenFetch(Connection):
        def fetchmany(self, n):
            raise RuntimeError('synthetic driver fetch failure')

    with pytest.raises(RuntimeError, match='driver fetch'):
        run(BrokenFetch([(META, [(1,)])]))
