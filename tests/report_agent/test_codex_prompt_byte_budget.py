"""UTF-8 input limits are finite even for small character counts."""
import pytest
from report_agent.agents.codex_exec import CodexExecClient
from report_agent.agents.base import DeterministicHardFailure

def test_unicode_prompt_rejects_utf8_bytes_over_budget_before_runtime():
 with pytest.raises(DeterministicHardFailure,match='byte limit'):
  CodexExecClient._build_prompt('bounded',{'source_notes':'字'*360000})

def test_small_unicode_prompt_preserves_original_source_text():
 text='业务原文及参数保留'
 assert text in CodexExecClient._build_prompt('bounded',{'source_notes':text})
