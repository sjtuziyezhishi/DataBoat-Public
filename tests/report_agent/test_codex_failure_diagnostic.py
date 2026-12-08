from report_agent.agents.codex_exec import sanitized_failure_diagnostic


def test_error_codes_are_classified_without_exposing_private_text():
    result=sanitized_failure_diagnostic('context_length_exceeded secret-business-data','')
    assert result['category']=='context_limit'
    assert len(result['diagnostic_sha256'])==64
    assert 'secret-business-data' not in str(result)


def test_unknown_diagnostics_remain_unknown_instead_of_guessed_network():
    assert sanitized_failure_diagnostic('', 'private diagnostic')['category']=='unknown'
    assert sanitized_failure_diagnostic('rate_limit_exceeded','')['category']=='rate_limit'
    assert sanitized_failure_diagnostic('invalid_api_key','')['category']=='authentication'
