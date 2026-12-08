import pytest
from report_agent.connectors.registered_native import RegisteredNativeReadonlyTransport
from report_agent.connectors.profiles import DatabaseProfile
from report_agent.execution.registered_namespaces import RegisteredNamespaceCatalog


def make(monkeypatch, tmp_path, identity=(0,0,0,0), database='warehouse'):
    import report_agent.connectors.registered_native as module
    secret=tmp_path/'credential.json';secret.write_text('{"user":"reader","password":"synthetic"}');secret.chmod(0o600)
    profile=DatabaseProfile('source','alias','127.0.0.1',1433,'warehouse',secret)
    monkeypatch.setattr(module,'load_profiles',lambda _: [profile])
    calls=[]
    class Cursor:
        description=[('id',)]
        def execute(self,sql):calls.append(sql);return self
        def fetchone(self):return identity if 'server_unsafe' in calls[-1] else (database,)
        def fetchmany(self,n):return [('1',)]
    class Connection:
        closed=False
        def cursor(self):return Cursor()
        def close(self):self.closed=True
    connection=Connection()
    def connect(*args,**kwargs):
        assert kwargs==dict(autocommit=True,readonly=True,timeout=15)
        return connection
    catalog=RegisteredNamespaceCatalog([{'database':'warehouse','schema':'dbo','table':'items','columns':[{'name':'id','type':'int'}],'source_sha256':'a'*64,'provenance':'synthetic'}])
    t=RegisteredNativeReadonlyTransport({'database':'warehouse','profiles_file':'/private/profiles.json','profile_id':'source'},catalog=catalog,connect=connect)
    return t,calls,connection


def test_native_uses_same_registered_readonly_gate_before_connect(monkeypatch,tmp_path):
    t,calls,c=make(monkeypatch,tmp_path)
    with pytest.raises(ValueError):t.fetch('DELETE FROM warehouse.dbo.items',1)
    assert calls==[]
    assert t.fetch('SELECT TOP (1) id FROM warehouse.dbo.items',1)==[{'id':'1'}]
    assert 'server_unsafe' in calls[0] and 'DB_NAME' in calls[1]
    assert t.preflight()['database_readonly_enforced'] is False
    assert t.preflight()['default_database_effective_permissions_readonly'] is True
    t.close();assert c.closed


@pytest.mark.parametrize('identity,database', [((1,0,0,0),'warehouse'),((0,0,0,0),'wrong')])
def test_native_identity_failure_closes_connection_before_business(monkeypatch,tmp_path,identity,database):
    t,calls,c=make(monkeypatch,tmp_path,identity,database)
    with pytest.raises(ValueError):t.fetch('SELECT TOP (1) id FROM warehouse.dbo.items',1)
    assert c.closed and not any('FROM warehouse' in sql for sql in calls)


def test_native_private_profile_has_explicit_database_override(monkeypatch,tmp_path):
    t,calls,c=make(monkeypatch,tmp_path)
    assert t.config['database']=='warehouse'
    t.close();assert calls==[]


def test_broker_transport_is_explicit_and_shared_by_all_roles(monkeypatch):
    from report_agent.evaluation import registered_broker as broker
    import report_agent.connectors.registered_native as native
    sentinel=object();calls=[]
    def factory(config,**kw):calls.append((config,kw));return sentinel
    monkeypatch.setattr(native,'RegisteredNativeReadonlyTransport',factory)
    assert broker.make_transport({'transport_kind':'registered_native_odbc','remote_resource_routes':[]},{'database':'warehouse'},sentinel) is sentinel
    assert calls==[({'database':'warehouse'},{'catalog':sentinel})]
    with pytest.raises(ValueError,match='transport'):
        broker.make_transport({'transport_kind':'guess'}, {},sentinel)
