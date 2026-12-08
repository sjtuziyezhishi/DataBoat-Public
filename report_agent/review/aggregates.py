"""Lossless, bounded projection of a reviewer's grouped aggregate results."""
from decimal import Decimal, InvalidOperation
import json
import sqlglot
from sqlglot import exp


def project_grouped_aggregates(sql, rows, *, max_groups=100):
    """Return dimension-qualified metrics, never an ungrouped entity-row view.

    The caller must use its independently validated read-only probe SQL and
    reject truncated results before calling. No generation context is needed.
    """
    tree = sqlglot.parse_one(sql, read="tsql")
    if not isinstance(tree, exp.Select) or tree.args.get("group") is None:
        raise ValueError("grouped aggregate SELECT required")
    if not isinstance(rows, list) or len(rows) > max_groups:
        raise ValueError("bounded aggregate groups required")
    dimensions, metrics = [], []
    for selected in tree.expressions:
        name = selected.alias_or_name
        if not name or isinstance(selected, exp.Star) or (isinstance(selected, exp.Column) and selected.is_star):
            raise ValueError("explicit aggregate output names required")
        (metrics if selected.find(exp.AggFunc) is not None else dimensions).append(name)
    expected = dimensions + metrics
    if not metrics or len(set(expected)) != len(expected):
        raise ValueError("unambiguous aggregate metrics required")
    output = {}
    for row in rows:
        if not isinstance(row, dict) or set(row) != set(expected):
            raise ValueError("result columns must match the aggregate SELECT")
        group = {name: None if row[name] is None else str(row[name]) for name in dimensions}
        prefix = "group=" + json.dumps(group, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        for metric in metrics:
            key = prefix + ";metric=" + metric
            if key in output:
                raise ValueError("duplicate aggregate dimension group")
            if row[metric] is None:
                output[key] = "unavailable"
                continue
            try:
                value = Decimal(str(row[metric]))
            except InvalidOperation as error:
                raise ValueError("numeric aggregate metric required") from error
            if not value.is_finite():
                raise ValueError("finite aggregate metric required")
            output[key] = str(value)
    return output
