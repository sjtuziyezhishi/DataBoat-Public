import json
import sqlite3
import pytest

def test_backup_keeps_all_observations_versions_and_never_overwrites(tmp_path):
    from core.semantics import KnowledgeStore
    from core.semantics.archive import backup_repository, repository_stats
    source=tmp_path/'private.sqlite';KnowledgeStore(source)
    with sqlite3.connect(source) as db:
        db.execute('CREATE TABLE knowledge_observations(sha256 TEXT PRIMARY KEY,record TEXT NOT NULL)')
        db.execute('INSERT INTO knowledge_observations VALUES(?,?)',('a'*64,json.dumps({'status':'observed','automatic_approval':False})))
    source_before=source.read_bytes()
    target=tmp_path/'backup.sqlite'
    receipt=backup_repository(source,target)
    assert receipt['integrity']=='ok' and receipt['observation_count']==1
    assert repository_stats(target)['observation_count']==1
    assert repository_stats(target)['entry_version_count']==0
    prior=target.read_bytes()
    with pytest.raises(FileExistsError):backup_repository(source,target)
    assert target.read_bytes()==prior
    assert source.read_bytes()==source_before
    with sqlite3.connect(source) as a,sqlite3.connect(target) as b:
        assert a.execute('SELECT * FROM knowledge_observations').fetchall()==b.execute('SELECT * FROM knowledge_observations').fetchall()

def test_stats_missing_database_does_not_create_one(tmp_path):
    from core.semantics.archive import repository_stats
    path=tmp_path/'missing.sqlite'
    with pytest.raises(FileNotFoundError):repository_stats(path)
    assert not path.exists()


def test_stats_cli_never_creates_tables_in_existing_observation_database(tmp_path):
    import subprocess,sys
    source=tmp_path/'observations.sqlite'
    with sqlite3.connect(source) as db:db.execute('CREATE TABLE knowledge_observations(sha256 TEXT,record TEXT)')
    before=source.read_bytes()
    result=subprocess.run([sys.executable,'-m','core.semantics','--db',str(source),'stats'],capture_output=True,text=True)
    assert result.returncode==0,result.stderr
    assert source.read_bytes()==before


def test_export_count_does_not_allow_a_proposal_to_hide_approved_rule(tmp_path):
    from core.semantics import KnowledgeStore
    from report_agent.knowledge.repository import export_repository
    from tests.report_agent.test_confirmed_knowledge import entry
    store=KnowledgeStore(tmp_path/'knowledge.sqlite');store.put(entry())
    store.put(entry(entry_id='replacement',status='proposed',supersedes='term-name'))
    result=export_repository(store,tmp_path/'snapshot')
    assert result['approved_entry_count']==1
