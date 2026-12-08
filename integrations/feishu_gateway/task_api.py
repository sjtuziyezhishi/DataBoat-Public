"""Actor-bound task access shared by local protocol clients."""
import json
from dataclasses import asdict


class Tasks:
    def __init__(self, gateway, actor):
        self.gateway = gateway
        self.actor = actor

    def submit(self, question, event_id, conversation="default", token=None):
        if not event_id or not conversation or (token is None and not question.strip()):
            raise ValueError("问题、事件标识和会话标识不能为空")
        self.gateway.directory.resolve(self.actor)
        return self.gateway.submit(
            self.actor, "mcp:" + conversation, "mcp:" + event_id, "mcp:" + event_id,
            question, question, token=token,
        )

    def get(self, job_id, after=0):
        if after < 0:
            raise ValueError("游标无效")
        with self.gateway.db() as db:
            job = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
            if (job is None or job["actor"] != json.dumps(asdict(self.actor))
                    or not self.gateway.authorized(job)):
                raise PermissionError("任务不可访问")
            events = db.execute(
                "SELECT rowid,payload FROM outbox WHERE job=? AND rowid>? ORDER BY rowid LIMIT 100",
                (job_id, after),
            ).fetchall()
            files = db.execute("SELECT * FROM attachments WHERE job=? ORDER BY format,id", (job_id,)).fetchall()
            result = json.loads(job["result"]) if job["result"] else {}
            # Explicit business fields keep diagnostics and local paths private.
            public_result = {name: result[name] for name in (
                "request_id", "session_id", "status", "answer", "answer_completion",
                "review_pending", "result_released", "memory_updated", "new_business_queries", "already_completed", "skill_confirmation", "semantic_confirmation",
            ) if name in result}
            from result_status import completion_view, pending_view
            if "answer_completion" in public_result:
                public_result["answer_completion"] = completion_view(public_result["answer_completion"])
            if "review_pending" in public_result:
                public_result["review_pending"] = pending_view(public_result["review_pending"])
            return {
                "job_id": job_id, "state": job["state"], "phase": job["phase"],
                "request_id": job["request_id"], "session_id": job["backend_session_id"],
                "result": public_result,
                "files": [self.gateway.files.public(file) for file in files],
                "events": [dict(cursor=e["rowid"], **json.loads(e["payload"])) for e in events],
                "cursor": events[-1]["rowid"] if events else after,
            }
