import pytest

from report_agent.connectors.identity_policy import verify_reader_identity, UnsafeDatabaseIdentity


class Cursor:
    def __init__(self, membership=(1, 1), error_number=102):
        self.membership = membership
        self.calls = []
        self.error_number = error_number

    def execute(self, sql):
        self.calls.append(sql)
        if len(self.calls) == 1:
            raise Exception('42000', f'[SQL Server] syntax or permission failure ({self.error_number})')

    def fetchone(self):
        return self.membership


def test_explicit_application_mode_can_identify_known_sysadmin_after_legacy_syntax_error():
    cursor = Cursor()
    assert verify_reader_identity(cursor, mode='application_guard_only') == (1, 1, 1, 1)
    assert len(cursor.calls) == 2
    assert 'CROSS APPLY' not in cursor.calls[1]
    assert 'IS_SRVROLEMEMBER' in cursor.calls[1]


@pytest.mark.parametrize('membership', [(0, 1), (None, 1), (1, None), (True, 1)])
def test_unknown_or_non_sysadmin_identity_is_not_authorized_by_the_compatibility_path(membership):
    with pytest.raises(UnsafeDatabaseIdentity):
        verify_reader_identity(Cursor(membership), mode='application_guard_only')


def test_strict_mode_and_other_errors_do_not_use_the_compatibility_path():
    cursor = Cursor()
    with pytest.raises(Exception):
        verify_reader_identity(cursor, mode='strict_reader')
    assert len(cursor.calls) == 1
    cursor = Cursor(error_number=229)
    with pytest.raises(Exception):
        verify_reader_identity(cursor, mode='application_guard_only')
    assert len(cursor.calls) == 1
