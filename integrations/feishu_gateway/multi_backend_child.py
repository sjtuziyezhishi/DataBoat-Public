"""Original backend environment, unchanged identity and execution functions."""
import json
import sys
from contextlib import redirect_stdout

from multi_identity import validate_backend_identity
from result_status import FormalIdentityRequired, safe_error_code
from multi_diagnostics import describe

wire = sys.stdout
stage = 'child_input'


def send(**value):
    print(json.dumps(value, ensure_ascii=False, default=str), file=wire, flush=True)


def dispatch(envelope):
    global stage
    stage = 'backend_import'
    from wenshu.v2.context import identity
    expected = envelope['grant']

    def check():
        try:
            actual = identity(expected['subject'], expected['department'])
        except Exception as error:
            if getattr(error, 'code', None) == 'permission_expired':
                raise PermissionError('backend_identity_expired') from None
            if isinstance(error, PermissionError) or getattr(error, 'code', None) == 'permission_denied':
                raise FormalIdentityRequired('backend_independent_identity_unavailable') from None
            raise
        validate_backend_identity(actual, expected)
        return actual

    stage = 'identity_check'
    initial = check()
    if envelope['operation'] == 'authorize':
        return {'subject': expected['subject'], 'role': expected['role'], 'read_only': True,
                'independent_identity': True}
    if envelope['operation'] == 'diagnose':
        stage = 'backend_import'
        import inspect
        from wenshu.v2.agent import ask
        stage = 'identity_check'
        stable = check() == initial
        return {'identity_ready': True, 'identity_stable': stable,
                'ask_parameters': list(inspect.signature(ask).parameters),
                'business_request_started': False}
    arguments = envelope['arguments']
    if arguments.get('subject') != expected['subject'] or arguments.get('department_id') != expected['department']:
        raise PermissionError('identity_argument_mismatch')

    def event(value):
        global stage
        stage = 'event_identity_check'
        if check() != initial:
            raise PermissionError('backend_authorization_changed')
        send(event=value)
        stage = 'backend_dispatch'

    from pilot_child import dispatch as original_dispatch
    stage = 'backend_dispatch'
    result = original_dispatch(envelope['operation'], arguments, event)
    stage = 'backend_result_check'
    if check() != initial:
        raise PermissionError('backend_authorization_changed')
    return result


if __name__ == '__main__':
    sys.path.insert(0, sys.argv[1])
    try:
        envelope = json.loads(sys.stdin.readline())
        with redirect_stdout(sys.stderr):
            send(result=dispatch(envelope))
    except Exception as error:
        send(error={'code': safe_error_code(error), **describe(error, stage)})
        raise SystemExit(1)
