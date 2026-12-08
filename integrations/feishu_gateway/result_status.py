"""Display only backend facts and known error categories, never raw exceptions."""
REASONS = {
    "request_budget_reached": "本轮处理预算已用尽，未完成部分请查看原回答。",
    "answer_review_paused": "答案核对尚未完成。",
    "final_verdict_incomplete": "最终核对尚未完成。",
    "block_review_incomplete": "部分内容的核对尚未完成。",
}
ERRORS = {
    "formal_identity_unavailable": "正式身份或独立管理员的后端接口尚未就绪，请联系负责人确认试点范围或接口契约。",
    "permission_denied": "当前身份无权访问所请求的数据。",
    "authorization_expired": "当前授权已过期，请联系负责人。",
    "identity_expired": "当前授权已过期，请联系负责人。",
    "review_resume_unavailable": "该请求没有可继续的审核。",
    **REASONS,
}


def safe_error_code(error):
    code = getattr(error, "code", None)
    if isinstance(code, str) and code in ERRORS:
        return code
    return "permission_denied" if isinstance(error, PermissionError) else "backend_error"


class FormalIdentityRequired(PermissionError):
    code = "formal_identity_unavailable"


class BackendCallError(RuntimeError):
    def __init__(self, code):
        self.code = code if code in ERRORS else "backend_error"
        super().__init__("Backend call failed")


def completion_view(value):
    if not isinstance(value, dict):
        return {}
    return {key: value[key] for key, allowed in
            (("status", {"partial", "incomplete", "success"}), ("reason", set(REASONS)))
            if isinstance(value.get(key), str) and value[key] in allowed}


def pending_view(value):
    if not isinstance(value, dict):
        return bool(value)
    return {key: value[key] for key, allowed in
            (("cause", set(REASONS)), ("action", {"resume-review"}))
            if isinstance(value.get(key), str) and value[key] in allowed} or True


def describe_result(result, job_id):
    completion = completion_view(result.get("answer_completion"))
    pending = result.get("review_pending")
    status = result.get("status")
    state = "incomplete" if pending else completion.get("status") or status
    if result.get("result_released") is False and state not in {"partial", "incomplete", "preview"}:
        state = "unreleased"
    if state in ("success", "chat") and not result.get("skill_followup_error") and not result.get("semantic_followup_error"):
        return None
    labels = {"partial": ("部分完成", "只展示后端已经交付的内容，尚未完成的部分未计为成功。"),
              "incomplete": ("待续审核", "当前答案尚未完成全部核对，不应视为完整结果。"),
              "preview": ("仅预览", "后端返回的是预览，不代表完整查询结果。"),
              "unreleased": ("结果尚未交付", "后端未确认结果已交付，不应视为完整查询成功。")}
    if state in {"success", "chat"}:
        title, text = "后置步骤异常", "答案已经返回，后续整理步骤出现异常；已交付内容保留。"
    else:
        title, text = labels.get(state, ("完成状态待核对", "后端未确认本次请求完整完成，请查看原回答。"))
    reasons = [completion.get("reason")]
    if isinstance(pending, dict):
        reasons.append(pending.get("cause"))
    for reason in dict.fromkeys(reason for reason in reasons if isinstance(reason, str)):
        if reason in REASONS:
            text += "\n" + REASONS[reason]
    if pending:
        text += "\n如需继续审核，可主动发送 /resume " + job_id + "；不会重新执行业务SQL。"
    return {"text": text, "title": title, "outcome": state if state in labels else "followup_error" if state in {"success", "chat"} else "unknown",
            "review_pending": pending_view(pending), "answer_completion": completion}


def describe_failure(error, answered, job_id):
    code = safe_error_code(error)
    title = "后续步骤中断" if answered else "访问被拒绝" if code == "permission_denied" else "任务未完成"
    text = ("答案已返回，后续步骤中断；已交付的答案和文件保留。" if answered
            else ERRORS.get(code, "本次任务未能完成，未将异常视为无数据或零值。"))
    return {"title": title, "text": text + "\n任务编号 " + job_id,
            "outcome": "followup_error" if answered else "denied" if code == "permission_denied" else "error"}
