"""Reversible factoring of repeated schema metadata; never drops table columns."""
import json

MARKER = '__evoquery_shared_schema_fields_v1__'


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def factor_schema_records(value):
    if isinstance(value, list):
        return [factor_schema_records(item) for item in value]
    if not isinstance(value, dict):
        return value
    output = {}
    for key, item in value.items():
        if key == 'schema_records' and isinstance(item, list) and len(item) >= 8 and all(isinstance(row, dict) for row in item):
            keys = set(item[0])
            for row in item[1:]:
                keys.intersection_update(row)
            common = {name: item[0][name] for name in sorted(keys)
                      if all(_json(row[name]) == _json(item[0][name]) for row in item[1:])}
            encoded = {MARKER: True, 'common': common,
                       'records': [{name: data for name, data in row.items() if name not in common} for row in item]}
            output[key] = encoded if common and len(_json(encoded)) < len(_json(item)) else item
        else:
            output[key] = factor_schema_records(item)
    return output


def restore_schema_records(value):
    if isinstance(value, list):
        return [restore_schema_records(item) for item in value]
    if not isinstance(value, dict):
        return value
    output = {}
    for key, item in value.items():
        if key == 'schema_records' and isinstance(item, dict) and set(item) == {MARKER, 'common', 'records'} and item[MARKER] is True:
            common, rows = item['common'], item['records']
            if not isinstance(common, dict) or not isinstance(rows, list) or any(not isinstance(row, dict) or set(row) & set(common) for row in rows):
                raise ValueError('Invalid shared-schema transport')
            output[key] = [{**common, **row} for row in rows]
        else:
            output[key] = restore_schema_records(item)
    return output
