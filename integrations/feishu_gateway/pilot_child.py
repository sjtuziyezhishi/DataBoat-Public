import json
import sys
from contextlib import redirect_stdout

wire = sys.stdout


def send(**message):
    print(json.dumps(message, ensure_ascii=False, default=str), file=wire, flush=True)


def dispatch(operation, args, event):
    from wenshu.v2.agent import ask
    if operation == "health":
        import inspect
        from wenshu.evaluation.workflow import source_fingerprint
        from wenshu.v2.resume import resume_review

        return {
            "python_version": sys.version.split()[0],
            "source_fingerprint": source_fingerprint(),
            "ask_parameters": list(inspect.signature(ask).parameters),
            "resume_parameters": list(inspect.signature(resume_review).parameters),
            "business_request_started": False,
        }
    from wenshu.v2.context import Memory, identity

    if operation == "ask":
        result = ask(**args, on_event=event)
        from backend_exports import export_request_tables
        export_request_tables(result, args, event)
        return result
    grant = identity(args["subject"], args["department_id"])
    memory = Memory()
    session = args["session_id"]
    if operation == "pending":
        from pending_views import pending_view
        return pending_view(memory.load(session, grant))
    if operation == "history":
        memory.load(session, grant)
        turns = memory.search_history(session, grant, limit=8)
        return [{key: turn.get(key) for key in
                 ("request_id", "question", "answer", "review_pending", "answer_completion")}
                for turn in reversed(turns)]
    if operation == "resume":
        from wenshu.v2.resume import resume_review

        memory.load(session, grant)
        record = memory.find_request(args["request_id"], grant)
        if (record.get("session_id") != session or record.get("role", grant["role"]) != grant["role"]
                or record.get("data_scope", grant["data_scope"]) != grant["data_scope"]):
            raise PermissionError("请求与当前会话或授权范围不一致")
        result = resume_review(args["request_id"], args["subject"],
                               department_id=args["department_id"], on_event=event, progress=args["progress"])
        from backend_exports import export_request_tables
        export_request_tables(result, args, event)
        return result
    raise ValueError("未知 Bridge 操作")


if __name__ == "__main__":
    sys.path.insert(0, sys.argv[1])
    envelope = json.loads(sys.stdin.readline())
    try:
        with redirect_stdout(sys.stderr):
            send(result=dispatch(envelope["operation"], envelope["arguments"], lambda data: send(event=data)))
    except Exception as error:
        from result_status import safe_error_code
        send(error={"code": safe_error_code(error)})
        raise SystemExit(1)
