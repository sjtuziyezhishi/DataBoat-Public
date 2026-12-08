"""Backend execution uses a separate process and JSON lines on stdout."""
import json
import subprocess
import uuid
from pathlib import Path


class Mock:
    def ask(self, question, grant, actor, session, progress, emit):
        ids = {"request_id": str(uuid.uuid4()), "session_id": session or str(uuid.uuid4())}
        if progress:
            emit(dict(ids, type="progress", message="Mock · 演示进度"))
        confirmation = question.startswith(("/save ", "/skip ", "/confirm-meaning ", "/reject-meaning "))
        answer = ("Mock · 演示确认回执" if confirmation else
                  f"Mock · 演示数据\n原问题：{question}\n\n| 项目 | 示例值 |\n| --- | --- |\n| A | 0 |\n| B | NULL |")
        emit(dict(ids, type="answer", answer=answer))
        if not confirmation:
            emit(dict(ids, type="skill_suggestion",
                      proposal={"id": "mock-" + ids["request_id"], "title": "Mock · 待确认技能"}))
        return dict(ids, status="success", answer=answer)


class MockFiles(Mock):
    """Explicit offline attachment scenario; no company data or model calls."""

    def ask(self, question, grant, actor, session, progress, emit):
        result = super().ask(question, grant, actor, session, progress, emit)
        if question.startswith(("/save ", "/skip ", "/confirm-meaning ", "/reject-meaning ")):
            return result
        emit(dict(type="table_export", request_id=result["request_id"], session_id=result["session_id"],
                  table_id="mock-complete-table", complete=True, mock=True,
                  columns=["项目", "值", "备注"], total_rows=3,
                  rows=[["A", 0, None], ["B", None, ""], ["含逗号,与换行\n", 12, "Mock"]]))
        return result


class Pilot:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.python = self.root / ".venv/bin/python"
        if not self.python.is_file() or not (self.root / "src/wenshu/v2/agent.py").is_file():
            raise RuntimeError("找不到后端环境或 ask 入口")

    def health(self):
        return self.call("health", {}, lambda event: None)

    def identity_args(self, grant):
        department = grant["pilot_department"]
        if grant["role"] != "employee" or department not in ("pilot", "comparison"):
            from result_status import FormalIdentityRequired
            raise FormalIdentityRequired("此身份需要正式后端授权接口")
        company = grant["company"]
        if not company.isascii() or not company.isalnum() or company.upper() == "ADMIN":
            raise PermissionError("试点公司编码无效")
        subject = f"local-test:{company}:feishu-pilot:{grant['subject'].split(':')[1]}"
        return dict(subject=subject, department_id=department)

    def ask(self, question, grant, actor, session, progress, emit):
        args = dict(question=question, **self.identity_args(grant), session_id=session,
                    progress=progress, execute=True, diagnostic=False, background_followup=False)
        return self.call("ask", args, emit)

    def history(self, grant, session):
        if not session:
            return []
        return self.call("history", dict(**self.identity_args(grant), session_id=session), lambda event: None)

    def pending(self, grant, session):
        if not session:
            return {"skills": [], "semantics": []}
        return self.call("pending", dict(**self.identity_args(grant), session_id=session), lambda event: None)

    def resume(self, request_id, grant, actor, session, progress, emit):
        args = dict(request_id=request_id, **self.identity_args(grant), session_id=session, progress=progress)
        return self.call("resume", args, emit)

    def call(self, operation, args, emit):
        script = Path(__file__).with_name("pilot_child.py").resolve()
        result = None
        failure = None
        with subprocess.Popen([str(self.python), "-B", str(script), str(self.root / "src")],
                              cwd=self.root, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, text=True, encoding="utf-8") as child:
            with child.stdin:
                child.stdin.write(json.dumps(dict(operation=operation, arguments=args)) + "\n")
            for line in child.stdout:
                message = json.loads(line)
                if "event" in message:
                    emit(message["event"])
                elif "error" in message:
                    failure = message["error"].get("code", "backend_error")
                else:
                    result = message["result"]
            returncode = child.wait()
            if failure is not None:
                from result_status import BackendCallError
                raise BackendCallError(failure)
            if returncode or result is None:
                raise RuntimeError("后端进程中断")
        return result


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--check-backend", required=True, help="Read-only backend root to probe through IPC")
    args = parser.parse_args()
    try:
        print(json.dumps(Pilot(args.check_backend).health(), ensure_ascii=False, indent=2))
    except Exception as error:
        print(json.dumps({"backend_check_error_type": type(error).__name__}))
        raise SystemExit(1)
