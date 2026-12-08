"""Credential columns are metadata-visible but never model sample values."""
import re
from sqlglot import exp


class SensitiveValueAccessError(ValueError):
    pass


def sensitive_column(name):
    compact = re.sub(r'[^a-z0-9]', '', str(name).casefold())
    return any(word in compact for word in (
        'password', 'passwd', 'pwd', 'accesstoken', 'refreshtoken', 'apikey',
        'clientsecret', 'privatekey', 'credential', 'connectionstring', 'providerstring'))


def reject_sensitive_value_columns(tree):
    if any(sensitive_column(column.name) for column in tree.find_all(exp.Column)):
        raise SensitiveValueAccessError('Credential value columns are unavailable for report/model queries')
