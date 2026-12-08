import pytest
from report_agent.evaluation.scratch_jobs import scratch_job


class Admin:
    autocommit=True
    timeout=0
    def __init__(self,identity=('master','127.0.0.1',15439,1),fail=None):self.identity=identity;self.calls=[];self.fail=fail
    def cursor(self):return self
    def execute(self,sql,*args):
        self.calls.append(sql)
        if self.fail and sql.startswith(self.fail):raise RuntimeError('synthetic setup failure')
        return self
    def fetchone(self):return self.identity


class Job:
    autocommit=False
    def __init__(self):self.closed=False;self.rolled_back=False;self.identity=None
    def cursor(self):return self
    def execute(self,sql):return self
    def fetchone(self):return self.identity
    def close(self):self.closed=True
    def rollback(self):self.rolled_back=True


def test_job_provisions_restricted_identity_and_cleans_only_owned_objects(monkeypatch):
    monkeypatch.setattr('report_agent.evaluation.scratch_jobs._prepare_snapshots',lambda p:[{'table':'source','source_sha256':'a'*64}])
    monkeypatch.setattr('report_agent.evaluation.scratch_jobs.load_snapshot',lambda *a,**k:{'row_count':2})
    admin=Admin();job=Job();seen=[]
    def connect(database,user,password):
        seen.append((database,user,password));job.identity=(database,'127.0.0.1',15439,0,0,user);return job
    with scratch_job(admin,connect,snapshots=[{}],port=15439) as work:
        assert work['connection'] is job and work['user'].startswith('job_')
        assert 'password' not in work
        assert not any(sql.startswith('DROP ') for sql in admin.calls)
    assert job.closed and job.rolled_back
    assert sum(sql.startswith('CREATE DATABASE ') for sql in admin.calls)==1
    assert sum(sql.startswith('DROP DATABASE ') for sql in admin.calls)==1
    assert sum(sql.startswith('DROP LOGIN ') for sql in admin.calls)==1
    assert any('GRANT SELECT ON SCHEMA::inputs' in sql for sql in admin.calls)
    assert not any('db_owner' in sql or 'db_ddladmin' in sql for sql in admin.calls)


@pytest.mark.parametrize('identity',[('master','192.0.2.1',15439,1),('company','127.0.0.1',15439,1),('master','127.0.0.1',1433,1)])
def test_reject_wrong_admin_target_before_create(monkeypatch,identity):
    monkeypatch.setattr('report_agent.evaluation.scratch_jobs._prepare_snapshots',lambda p:[])
    a=Admin(identity)
    with pytest.raises(ValueError):
        with scratch_job(a,lambda *a:Job(),snapshots=[{}],port=15439):pass
    assert len(a.calls)==1


@pytest.mark.parametrize('failure,db_drops,login_drops',[('CREATE DATABASE ',0,0),('CREATE LOGIN ',1,0),('CREATE USER ',1,1)])
def test_setup_failure_never_drops_objects_it_did_not_create(monkeypatch,failure,db_drops,login_drops):
    monkeypatch.setattr('report_agent.evaluation.scratch_jobs._prepare_snapshots',lambda p:[])
    a=Admin(fail=failure)
    with pytest.raises(RuntimeError):
        with scratch_job(a,lambda *a:Job(),snapshots=[{}],port=15439):pass
    assert sum(sql.startswith('DROP DATABASE ') for sql in a.calls)==db_drops
    assert sum(sql.startswith('DROP LOGIN ') for sql in a.calls)==login_drops


def test_invalid_snapshot_never_reaches_database():
    a=Admin()
    with pytest.raises(ValueError):
        with scratch_job(a,lambda *a:Job(),snapshots=[{}],port=15439):pass
    assert not a.calls


def test_connection_factory_cannot_substitute_privileged_identity(monkeypatch):
    monkeypatch.setattr('report_agent.evaluation.scratch_jobs._prepare_snapshots',lambda p:[])
    a=Admin();job=Job();job.identity=('master','127.0.0.1',15439,1,1,'dbo')
    with pytest.raises(ValueError):
        with scratch_job(a,lambda *a:job,snapshots=[{}],port=15439):pytest.fail('must not yield')
    assert job.closed and job.rolled_back
    assert any(s.startswith('DROP DATABASE ') for s in a.calls)


def test_snapshot_load_failure_cleans_job_before_account_is_exposed(monkeypatch):
    monkeypatch.setattr('report_agent.evaluation.scratch_jobs._prepare_snapshots',lambda p:[{}])
    def fail(*a,**k):raise RuntimeError('synthetic loader failure')
    monkeypatch.setattr('report_agent.evaluation.scratch_jobs.load_snapshot',fail)
    a=Admin();connected=[]
    with pytest.raises(RuntimeError,match='loader failure'):
        with scratch_job(a,lambda *a:connected.append(a),snapshots=[{}],port=15439):pass
    assert not connected and any(s.startswith('DROP DATABASE ') for s in a.calls)
    assert not any(s.startswith('GRANT SELECT') for s in a.calls)


def test_cleanup_failure_is_not_reported_as_success(monkeypatch):
    monkeypatch.setattr('report_agent.evaluation.scratch_jobs._prepare_snapshots',lambda p:[])
    a=Admin(fail='DROP DATABASE ');job=Job()
    def connect(db,user,password):job.identity=(db,'127.0.0.1',15439,0,0,user);return job
    with pytest.raises(RuntimeError,match='cleanup incomplete'):
        with scratch_job(a,connect,snapshots=[{}],port=15439):pass
    assert job.closed and any(s.startswith('DROP LOGIN ') for s in a.calls)


def test_explicit_source_collation_is_applied_only_to_new_owned_job(monkeypatch):
    monkeypatch.setattr('report_agent.evaluation.scratch_jobs._prepare_snapshots',lambda p:[])
    admin=Admin();job=Job()
    def connect(db,user,password):job.identity=(db,'127.0.0.1',15439,0,0,user);return job
    with scratch_job(admin,connect,snapshots=[{}],port=15439,database_collation='Chinese_PRC_CI_AS'):pass
    assert any(sql.startswith('CREATE DATABASE ') and sql.endswith(' COLLATE Chinese_PRC_CI_AS') for sql in admin.calls)
    bad=Admin()
    with pytest.raises(ValueError):
        with scratch_job(bad,connect,snapshots=[{}],port=15439,database_collation='x; DROP DATABASE master'):pass
    assert bad.calls==[]
