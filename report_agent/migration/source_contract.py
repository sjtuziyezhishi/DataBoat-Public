"""Apply Manager-verified source normalization without changing the CPT contract."""
import hashlib
import re


def apply_source_normalization(source: dict, contract: dict) -> dict:
    if contract.get('original_sql_sha256') != source['source_sql_sha256']:
        raise ValueError('normalization source fingerprint does not match')
    proof = contract.get('equivalence_proof', {})
    comparisons = proof.get('comparisons', ())
    if not proof.get('static_basis') or not comparisons or any(
        type(row.get('original_rows')) is not int or row['original_rows'] < 0
        or row.get('original_rows') != row.get('normalized_rows')
        or row.get('original_only_rows') != 0 or row.get('normalized_only_rows') != 0
        or not re.fullmatch(r'[a-f0-9]{64}', row.get('receipt_sha256', ''))
        for row in comparisons
    ):
        raise ValueError('normalization lacks exact source equivalence evidence')
    normalized = contract.get('normalized_sql')
    if not isinstance(normalized, str) or not normalized.strip():
        raise ValueError('normalized source SQL must be nonempty')
    active = contract.get('active_parameters', ())
    if not isinstance(active, list) or len(active) != len(set(active)) or not set(active).issubset(source['source_parameters']):
        raise ValueError('normalization changes the declared parameter contract')
    tables=contract.get('normalized_table_refs', source.get('source_table_refs', ()))
    if not set(tables).issubset(source.get('source_table_refs', ())):
        raise ValueError('normalization introduces an unknown source table')
    return {**source, 'source_sql': normalized,
            'source_sql_sha256': hashlib.sha256(normalized.encode('utf-8')).hexdigest(),
            'source_original_sql': source['source_sql'],
            'source_original_sql_sha256': source['source_sql_sha256'],
            'source_parameters': list(active),
            'source_table_refs': list(tables),
            'source_declared_parameters': list(source['source_parameters']),
            'source_normalization_proof': proof}
