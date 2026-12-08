import pytest
from report_agent.review.delivery_checks import summarize_delivery_checks


def fixture():
    state={'candidate_sha256':'a'*64,'datasets':[{'ordinal':1,'current_state':'query_attached','sql_sha256':'b'*64}]}
    counts={'candidate_sha256':'a'*64,'results':[{'dataset':'dataset-001','sql_sha256':'b'*64,'full_rows':7,'limit':10,'would_truncate':False,'collected_at':'2026-10-31T00:00:00Z'}]}
    return state,counts


def test_counts_summary_preserves_scope_and_cannot_approve_business():
    state,counts=fixture();s=summarize_delivery_checks(state,counts)
    assert s['checked_sources']==1 and s['untruncated_sources']==1
    assert s['business_approval'] is False
    assert s['observed_at']=='2026-10-31T00:00:00Z'


@pytest.mark.parametrize('change',['version','sql','duplicate','missing','false_truncation_flag','bool_count'])
def test_stale_or_incomplete_counts_cannot_be_published_as_current(change):
    state,counts=fixture()
    if change=='version':counts['candidate_sha256']='c'*64
    if change=='sql':counts['results'][0]['sql_sha256']='c'*64
    if change=='duplicate':counts['results']*=2
    if change=='missing':counts['results']=[]
    if change=='false_truncation_flag':counts['results'][0]['full_rows']=12
    if change=='bool_count':counts['results'][0]['full_rows']=True
    with pytest.raises(ValueError):summarize_delivery_checks(state,counts)


def test_true_truncation_is_reported_without_fabricating_success():
    state,counts=fixture();counts['results'][0].update(full_rows=12,would_truncate=True)
    s=summarize_delivery_checks(state,counts)
    assert s['untruncated_sources']==0 and s['truncated_sources']==1


def test_summary_keeps_the_actual_observation_parameters():
    state,counts=fixture()
    counts['parameters']={'dates':'2027-01-01','cinvtype':''}
    summary=summarize_delivery_checks(state,counts)
    assert summary['parameters']==counts['parameters']
    counts['parameters']['dates']='changed'
    assert summary['parameters']['dates']=='2027-01-01'


def test_duplicate_current_dataset_identity_is_rejected():
    state,counts=fixture();state['datasets']*=2
    with pytest.raises(ValueError):summarize_delivery_checks(state,counts)
