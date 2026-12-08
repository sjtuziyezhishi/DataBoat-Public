"""Bounded diagnostic categories only; never serialize exception messages."""
STAGES = {'child_input', 'backend_import', 'identity_check', 'backend_dispatch',
          'event_identity_check', 'backend_result_check', 'bridge_wire', 'bridge_exit',
          'api_authorize', 'api_dispatch', 'api_event_store', 'api_result_store'}
TYPES = {'RuntimeError', 'ValueError', 'TypeError', 'KeyError', 'AttributeError',
         'ImportError', 'ModuleNotFoundError', 'PermissionError', 'FileNotFoundError',
         'TimeoutExpired', 'TimeoutError', 'OperationalError', 'IntegrityError',
         'JSONDecodeError', 'UnicodeDecodeError', 'BrokenPipeError', 'OSError',
         'QueryError', 'BackendCallError', 'FormalIdentityRequired'}


def categories(error_type, stage):
    return {'error_type': error_type if error_type in TYPES else 'OtherError',
            'error_stage': stage if stage in STAGES else 'unknown'}


def describe(error, stage):
    # Only our concrete exception carries already-sanitized child categories.
    if type(error) is DiagnosticBackendError:
        return categories(error.error_type, error.error_stage)
    return categories(type(error).__name__, stage)


from result_status import BackendCallError


class DiagnosticBackendError(BackendCallError):
    def __init__(self, code, detail):
        super().__init__(code)
        safe = categories(detail.get('error_type'), detail.get('error_stage'))
        self.error_type, self.error_stage = safe['error_type'], safe['error_stage']
