"""Trusted per-business profile reaches the formal HTML job, never chat config."""
import json
from pathlib import Path
import pytest

from core.semantics import KnowledgeStore
from report_agent.portal.core import Portal
from tests.report_agent.test_html_portal import config,request


def test_portal_profile_context_reaches_new_and_followup_jobs(tmp_path):
    cfg=config(tmp_path);db=tmp_path/'shared.sqlite';KnowledgeStore(db)
    context=dict(report_ids=['original-inventory'],terms=['amount'],on_date='2026-11-26',
        scope=['business-report:original-inventory'])
    cfg['knowledge_db']=str(db)
    cfg['profiles']['sample']['business_knowledge_context']=context
    portal=Portal(cfg)
    first=portal.create(request(),'operator')
    second=portal.create({**request(),'idempotency_key':'followup','parent_id':first['id']},'operator')
    for task in (first,second):
        directory=Path(portal.store.get(task['id'])['data']['directory'])
        job=json.loads((directory/'job.json').read_text(encoding='utf8'))
        assert job['business_knowledge_context']==context
        assert job['knowledge_db']==str(db.resolve())
    assert 'business_knowledge_context' not in str(portal.public_profiles())
    with pytest.raises(ValueError,match='不支持'):
        portal.create({**request(),'business_knowledge_context':context},'operator')


def test_portal_definition_context_requires_explicit_repository(tmp_path):
    cfg=config(tmp_path)
    cfg['profiles']['sample']['business_knowledge_context']=dict(
        report_ids=['inventory'],terms=['amount'],on_date='2026-11-26',scope=['inventory'])
    with pytest.raises(ValueError,match='knowledge|database|知识'):
        Portal(cfg)
