"""Normalize owned saved backend artifacts without running another query."""
import hashlib
import json


def selected_queries(record):
    queries = [*record.get("queries", []),
               *[dict(query, id=evidence_id) for evidence_id, query in record.get("reused_queries", {}).items()]]
    handoff = record.get("research_handoff") or {}
    included = handoff.get("evidence_query_ids")
    excluded = {item["query_id"] for item in handoff.get("excluded_queries", [])}
    return [query for query in queries if query.get("id") not in excluded
            and (included is None or query.get("id") in included)]


def table_snapshot(query, artifact, table, result):
    actual = table["artifact"]
    rows = table["rows"]
    columns = table["columns"]
    total = table["total_rows"]
    if (artifact.get("complete") is not True or actual.get("complete") is not True
            or actual["id"] != artifact["id"]
            or table.get("offset") != 0 or table.get("truncated") is not False
            or table.get("returned_rows") != total or total != len(rows)
            or actual["total_rows"] != total or artifact["total_rows"] != total
            or artifact["columns"] != columns or actual["columns"] != columns
            or any(not isinstance(row, list) or len(row) != len(columns) for row in rows)):
        raise ValueError("已保存结果的完整性或行列数不一致")
    digest = hashlib.sha256()
    for row in rows:
        digest.update((json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n").encode())
    if digest.hexdigest() != artifact["sha256"] or actual["sha256"] != artifact["sha256"]:
        raise ValueError("已保存结果与原始摘要不一致")
    return {
        "type": "table_export", "request_id": result["request_id"], "session_id": result["session_id"],
        "table_id": artifact["id"], "query_id": query["id"], "complete": True,
        "columns": columns, "rows": rows, "total_rows": total, "mock": False,
    }


def export_request_tables(result, args, emit):
    if not result.get("result_released") or not result.get("request_id") or not result.get("session_id"):
        return

    def failed():
        emit({"type": "notice", "request_id": result["request_id"], "session_id": result["session_id"],
              "message": "已有答案已返回，部分完整附件暂未交付，请联系负责人核对原请求。"})

    try:
        from wenshu.v2.context import Memory, identity
        from wenshu.v2.result_files import read

        grant = identity(args["subject"], args.get("department_id"))
        memory = Memory()
        memory.load(result["session_id"], grant)
        record = memory.find_request(result["request_id"], grant)
        if (record.get("session_id") != result["session_id"]
                or record.get("role", grant["role"]) != grant["role"]
                or record.get("data_scope", grant["data_scope"]) != grant["data_scope"]
                or record.get("result_released") is not True):
            raise PermissionError("请求与当前会话或授权范围不一致")
        queries = selected_queries(record)
    except Exception:
        failed()
        return
    seen = set()
    for query in queries:
        artifact = query.get("result", {}).get("artifact")
        if not artifact:
            continue
        try:
            if artifact["id"] in seen:
                continue
            table = read(artifact, grant, offset=0, limit=None)
            emit(table_snapshot(query, artifact, table, result))
            seen.add(artifact["id"])
        except Exception:
            failed()
