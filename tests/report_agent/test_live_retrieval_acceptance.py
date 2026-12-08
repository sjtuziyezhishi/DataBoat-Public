import importlib.util
from pathlib import Path
import pytest
p=Path(__file__).resolve().parents[2]/'scripts/verify_excel_portal_delivery.py'
spec=importlib.util.spec_from_file_location('excel_smoke',p);module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)

def test_actual_retrieval_acceptance_rejects_empty_html_and_missing_provenance():
 check=module.verify_retrieval
 with pytest.raises(ValueError):check(None,['f'],1)
 snap={'columns':[{'name':'f'}],'rows':[['actual']],'executed_at':'2026-11-23T00:00:00Z','query_sha256':'a'*64,'source_id':'registered'}
 assert check(snap,['f'],1)['row_count']==1
 with pytest.raises(ValueError):check({**snap,'rows':[]},['f'],1)
 assert check({**snap,'rows':[]},['f'],0)['row_count']==0
 with pytest.raises(ValueError):check({**snap,'executed_at':None},['f'],1)
 with pytest.raises(ValueError):check(snap,['other_field'],1)
