import pytest
from unittest.mock import patch
from report_agent.review.chroot_runtime import chroot_arguments
from report_agent.review.runtime_isolation import run_isolated

def test_reviewer_paths_are_replaced_with_private_root_paths():
    args=['codex','exec','--ephemeral','--ignore-user-config','--sandbox','read-only','-C','/project','--output-schema','/tmp/schema.json','--output-last-message','/tmp/review-output/result.json','-']
    result=chroot_arguments(args,'/private-root')
    assert result[:2]==['chroot','--userspec=65534:65534']
    assert '/project' not in result
    assert '/input/output.schema.json' in result
    assert '/output/result.json' in result
    assert '/review' in result
    with pytest.raises(ValueError):chroot_arguments([v.replace('read-only','workspace-write') for v in args],'/private-root')


def test_explicit_chroot_selection_has_no_silent_fallback():
    kwargs=dict(binary='native',auth_file='auth',input_text='prompt',cwd='workspace',
                env={'EVOQUERY_REVIEW_ISOLATION_BACKEND':'chroot'},timeout_seconds=5)
    with patch('report_agent.review.runtime_isolation.sys.platform','linux'), patch('report_agent.review.chroot_runtime.run_chroot',return_value='result') as run:
        assert run_isolated('runner',['native'],**kwargs)=='result'
        assert run.call_count==1
    kwargs['env']['EVOQUERY_REVIEW_ISOLATION_BACKEND']='disabled'
    with patch('report_agent.review.runtime_isolation.sys.platform','linux'), pytest.raises(ValueError,match='backend'):
        run_isolated('runner',['native'],**kwargs)
