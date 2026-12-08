"""Synthetic HTML revision snapshots; no enterprise or model access."""
import hashlib
import json
import sqlite3
from pathlib import Path

import pytest

from core.semantics import KnowledgeStore
from report_agent.requirements.workflow import run_job
from report_agent.requirements.demo import SyntheticModel


def read(path):
    return json.loads(Path(path).read_text(encoding='utf8'))


def observed(database):
    with sqlite3.connect(database) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='knowledge_observations'").fetchone():return []
        return [json.loads(r[0]) for r in db.execute('SELECT record FROM knowledge_observations')]


@pytest.fixture
def snapshot_job(tmp_path):
    from report_agent.requirements.demo import build_demo
    build_demo(tmp_path)
    job=read(tmp_path/'job.json')
    requirement=read(tmp_path/'requirement.json')
    requirement.update(revision_id='r2',parent_revision_id='r1')
    (tmp_path/'requirement.json').write_text(json.dumps(requirement),encoding='utf8')
    snapshot=dict(report_id=requirement['report_id'],revision_id='r1',task_id='a'*32,
        candidate_sha256='b'*64,bundle_sha256='c'*64,automatic_approval=False,
        candidate_answers=[],final_reviews=[],submissions=[],
        warning_answers=[dict(role='finance',reviewer='SYNTHETIC reviewer',answer='Synthetic net amount rule')])
    source=tmp_path/'previous-feedback.json'
    source.write_text(json.dumps(snapshot,ensure_ascii=False,indent=2),encoding='utf8')
    raw=source.read_bytes()
    bank=tmp_path/'knowledge.sqlite';KnowledgeStore(bank)
    job.update(knowledge_db=str(bank),previous_feedback_file=str(source),
        previous_feedback_sha256=hashlib.sha256(raw).hexdigest())
    (tmp_path/'job.json').write_text(json.dumps(job),encoding='utf8')
    return tmp_path,bank,source,raw,job


def test_live_html_archives_exact_parent_snapshot_once_without_approval(snapshot_job):
    root,bank,source,raw,job=snapshot_job
    first=run_job(root/'job.json',stage='prepare',live=True,client=SyntheticModel())
    assert first['feedback_capture']['state']=='captured'
    assert len(observed(bank))==1
    observation=observed(bank)[0]
    assert observation['candidate_sha256']=='b'*64
    assert observation['parent_sha256']=='b'*64
    original=observation['original_record']['original']
    assert original['source_format']=='portal_frozen_revision_snapshot'
    assert original['payload'].encode('utf8')==raw
    assert observation['automatic_approval'] is False
    with sqlite3.connect(bank) as db:
        assert db.execute('SELECT COUNT(*) FROM confirmed_knowledge').fetchone()[0]==0
    second=run_job(root/'job.json',stage='prepare',live=True,client=SyntheticModel())
    assert second['feedback_capture']['state']=='captured'
    assert len(observed(bank))==1 and source.read_bytes()==raw


def test_nonlive_html_does_not_archive_snapshot(snapshot_job):
    root,bank,source,raw,job=snapshot_job
    result=run_job(root/'job.json',stage='prepare')
    assert 'feedback_capture' not in result and observed(bank)==[]


def test_later_snapshot_for_same_parent_has_distinct_immutable_source_identity(snapshot_job):
    from core.semantics.portal_feedback import capture_html_feedback
    root,bank,source,raw,job=snapshot_job
    requirement=read(root/'requirement.json')
    for index in range(2):
        if index:
            snapshot=read(source)
            snapshot['warning_answers'].append({'role':'it','answer':'SYNTHETIC later reply'})
            source.write_text(json.dumps(snapshot),encoding='utf8')
        output=root/('capture-'+str(index));output.mkdir()
        result=capture_html_feedback(database=bank,snapshot_path=source,
            expected_sha256=hashlib.sha256(source.read_bytes()).hexdigest(),
            requirement=requirement,output=output)
        assert result['state']=='captured'
    rows=observed(bank)
    assert len(rows)==2 and len({r['feedback_ref'] for r in rows})==2
    assert any(r['original_record']['original']['payload'].encode('utf8')==raw for r in rows)
    assert all(r['automatic_approval'] is False for r in rows)


@pytest.mark.parametrize('change',['hash','report','parent'])
def test_bad_html_snapshot_is_visible_manager_task_without_blocking_report(snapshot_job,change):
    root,bank,source,raw,job=snapshot_job
    if change=='hash':source.write_bytes(raw+b' ')
    else:
        snapshot=read(source)
        snapshot['report_id' if change=='report' else 'revision_id']='other'
        source.write_text(json.dumps(snapshot),encoding='utf8')
        job['previous_feedback_sha256']=hashlib.sha256(source.read_bytes()).hexdigest()
        (root/'job.json').write_text(json.dumps(job),encoding='utf8')
    result=run_job(root/'job.json',stage='prepare',live=True,client=SyntheticModel())
    assert result['feedback_capture']['state']=='failed'
    assert observed(bank)==[]
    assert result['state']=='awaiting_confirmation'
    assert result['technical_tasks'][-1]['owner']=='framework_manager'
    assert result['technical_tasks'][-1]['requires_company_answer'] is False


def test_portal_revision_job_pins_frozen_feedback_source(tmp_path):
    from tests.databoat.test_html_revision_feedback import warning_report
    from tests.report_agent.test_html_portal import request
    portal,parent,_=warning_report(tmp_path)
    child=portal.create({**request(), 'parent_id':parent['id'],'idempotency_key':'synthetic-next'},'synthetic-member')
    directory,_=portal._paths(portal.store.get(child['id']))
    job=read(directory/'job.json');source=Path(job['previous_feedback_file'])
    assert hashlib.sha256(source.read_bytes()).hexdigest()==job['previous_feedback_sha256']
    snapshot=read(source)
    assert snapshot['report_id']==parent['report_id']
    assert snapshot['revision_id']=='r1'


def test_capture_failure_survives_status_reload_and_nonlive_render(snapshot_job):
    root,bank,source,raw,job=snapshot_job
    source.write_bytes(raw+b' ')
    first=run_job(root/'job.json',stage='prepare',live=True,client=SyntheticModel())
    status=Path(first['candidate']).parent/'status.json'
    assert read(status)['feedback_capture']['state']=='failed'
    second=run_job(root/'job.json',stage='render')
    assert second['feedback_capture']==first['feedback_capture']
    assert read(status)['technical_tasks']==first['technical_tasks']
    assert observed(bank)==[]


def test_portal_detail_keeps_manager_capture_diagnostic_after_restart(tmp_path):
    from tests.databoat.test_html_revision_feedback import warning_report
    from report_agent.portal.core import Portal
    portal,parent,_=warning_report(tmp_path)
    _,root=portal._paths(portal.store.get(parent['id']))
    status=read(root/'status.json')
    status['technical_tasks']=[{'kind':'feedback_capture_failed','owner':'framework_manager',
        'requires_company_answer':False,'receipt_file':'/private/receipt.json'}]
    (root/'status.json').write_text(json.dumps(status),encoding='utf8')
    detail=Portal(portal.config).detail(parent['id'],'it')
    assert detail['technical_tasks']==[{'kind':'feedback_capture_failed','owner':'framework_manager',
        'requires_company_answer':False}]
    assert '/private/receipt.json' not in json.dumps(detail)
