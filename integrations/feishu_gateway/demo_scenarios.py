"""Explicit /demo controls, reachable only through the synthetic Demo bridge."""
import uuid

from bridge import MockFiles


class DemoScenarios(MockFiles):
    def ask(self, question, grant, actor, session, progress, emit):
        scenario = question.removeprefix("/demo ") if question.startswith("/demo ") else None
        if scenario not in {"table", "long", "partial", "incomplete", "preview", "denied", "error", "followup-error"}:
            return super().ask(question, grant, actor, session, progress, emit)
        if grant.get("role") != "demo":
            raise PermissionError("Synthetic Demo only")
        ids = {"request_id": str(uuid.uuid4()), "session_id": session or str(uuid.uuid4())}
        if progress:
            emit(dict(ids, type="progress", message="Mock · 展示场景测试"))
        if scenario == "denied":
            raise PermissionError("Mock private rejection details")
        if scenario == "error":
            raise RuntimeError("Mock private failure details")
        snapshot = None
        if scenario in {"table", "long"}:
            columns = ["项目", "值", "备注"]
            rows = ([["编号00123", 0, None], ["空值样例", None, ""],
                     ["长规格样例", "规格原文" * 30, "Mock"]] if scenario == "table" else
                    [["项目{:03d}".format(index), index, None if index % 2 else ""] for index in range(1, 37)])
            answer = "Mock · 表格展示样例\n\n| " + " | ".join(columns) + " |\n| --- | --- | --- |\n"
            answer += "".join("| " + " | ".join("NULL" if value is None else str(value) for value in row) + " |\n" for row in rows)
            if scenario == "long":
                answer += "\nMock · 长正文开始\n" + "".join(
                    "段落{:03d}：".format(index) + "完整规格😀、零值0、空值NULL、期间与单位均为模拟文本。" * 12 + "\n"
                    for index in range(1, 41)) + "Mock · 长正文结束，全部40段已提供。\n"
            snapshot = dict(ids, type="table_export", table_id="demo-" + scenario, mock=True,
                            complete=True, columns=columns, rows=rows, total_rows=len(rows))
        else:
            answer = {"partial": "Mock · 部分完成样例\n已核验：A=0，B=NULL。剩余明细未完成，不能视为完整结果。",
                      "incomplete": "Mock · 待续审核样例\n仅展示已经核验的内容，整份答案尚未完成核对。",
                      "preview": "Mock · 预览样例\n这里只是预览，未交付完整查询结果。",
                      "followup-error": "Mock · 已交付答案样例\n已核验A=0，答案应在后置失败后保留。"}[scenario]
        emit(dict(ids, type="answer", answer=answer))
        if snapshot:
            emit(snapshot)
        if scenario == "followup-error":
            raise OSError("Mock private followup failure")
        result = dict(ids, answer=answer, status="success", result_released=True)
        if scenario == "partial":
            result.update(status="partial", answer_completion={"status": "partial", "reason": "request_budget_reached"})
        elif scenario == "incomplete":
            result.update(status="incomplete", review_pending={"request_id": ids["request_id"],
                          "cause": "answer_review_paused", "action": "resume-review"})
        elif scenario == "preview":
            result.update(status="preview", result_released=False)
        return result

    def resume(self, request_id, grant, actor, session, progress, emit):
        if grant.get("role") != "demo":
            raise PermissionError("Synthetic Demo only")
        result = dict(request_id=request_id, session_id=session, status="success", result_released=True,
                      new_business_queries=0, answer="Mock · 演示续审核回执，未执行模型或SQL。")
        emit(dict(result, type="answer"))
        return result
