import json
from report_agent.presentation.html_report import normalize_pending

def test_empty_report_warnings_are_unique_readable_and_honest():
 warning={'code':'semantic_confirmation_pending','message':'Metadata does not establish business mapping, organization, grain, filters or joins'}
 result=normalize_pending([warning,json.dumps(warning),'待核对报表，尚未获得最终确认；当前仅展示最多20行真实样本，不代表完整数据。'],has_snapshot=False)
 assert len(result)==2
 assert all('semantic_confirmation_pending' not in x and '真实样本' not in x for x in result)
 assert any('尚未取得' in x for x in result)


def test_snapshot_removes_historical_execution_claims_but_keeps_real_issue():
 result=normalize_pending(['当前尚未取得数据；仅展示表头。','需IT确认本版方案；未执行查询。',
    '当前未取得可安全展示的数据；字段已保留。','采购金额计价单位需说明'],has_snapshot=True)
 assert result==['采购金额计价单位需说明']


def test_no_snapshot_never_claims_actual_sample_even_legacy_wording():
 result=normalize_pending(['当前仅展示最多20行真实样本','当前仅展示最多20行真实样本'],has_snapshot=False)
 assert len(result)==1 and '真实样本' not in result[0]
