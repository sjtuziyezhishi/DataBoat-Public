"""Evaluator-owned SELECT preconditions checked around every relation read.

These constraints never filter a business relation. A failed constraint blocks
execution evidence, rather than dropping split rows or duplicating line money.
Compilation and execution callbacks must use the broker's ordinary readonly gate.
"""
import hashlib


class ReferencePreconditionFailed(ValueError):
    def __init__(self, evidence):
        super().__init__('Reference contract precondition failed')
        self.evidence = evidence


def prepare_reference_preconditions(records, compile_query):
    if records is None:
        return []
    if not isinstance(records, list) or not 1 <= len(records) <= 8:
        raise ValueError('One to eight explicit reference preconditions required')
    plans = []; seen = set()
    for record in records:
        if not isinstance(record, dict) or set(record) != {'id', 'query', 'query_sha256', 'purpose'}:
            raise ValueError('Closed reference precondition record required')
        rid = record['id']; query = record['query']; purpose = record['purpose']
        if not isinstance(rid, str) or not rid.strip() or rid in seen:
            raise ValueError('Unique reference precondition identities required')
        if not isinstance(purpose, str) or not purpose.strip():
            raise ValueError('Reference precondition purpose required')
        if (not isinstance(query, str) or len(query.encode()) > 128 * 1024
                or hashlib.sha256(query.encode()).hexdigest() != record['query_sha256']):
            raise ValueError('Reference precondition fingerprint mismatch')
        seen.add(rid)
        # The callback binds the same explicit parameters and certifies sources,
        # columns, functions, routes and one integer result through common gates.
        compiled = compile_query(query)
        plans.append({**record, **compiled})
    return plans


def zero_violation_table(table):
    if not isinstance(table,dict) or table.get('columns') != [{'name':'violations','type':'integer'}]:
        return False
    rows=table.get('rows')
    return (type(rows) is list and len(rows)==1 and type(rows[0]) is list and len(rows[0])==1
            and type(rows[0][0]) is int and rows[0][0]==0)


def measure_reference_preconditions(plans, fetch_table, *, phase):
    observations = []
    for plan in plans:
        table = fetch_table(plan)
        valid = zero_violation_table(table)
        observation = {'id': plan['id'], 'purpose': plan['purpose'], 'phase': phase,
                       'query_sha256': plan['query_sha256'],
                       'bound_query_sha256': plan['bound_query_sha256'],
                       'observed': table, 'passed': valid}
        observations.append(observation)
        if not valid:
            raise ReferencePreconditionFailed(observations)
    return observations
