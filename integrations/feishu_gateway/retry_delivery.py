"""One explicit outbound retry while the receiver is stopped. Never calls ask."""
import argparse
import json
import os
from pathlib import Path

from bot import Transport
from configuration import directory_from_environment, load_config
from gateway import Gateway
from process_lock import acquire


def retry_once(gateway, transport, outbox_id):
    with gateway.db() as db:
        row = db.execute("SELECT rowid,* FROM outbox WHERE id=?", (outbox_id,)).fetchone()
        if row is None:
            raise ValueError("Unknown delivery")
        if row["receipt"] is not None:
            return {"outbox_id": outbox_id, "already_delivered": True}
        earlier = db.execute("""SELECT id FROM outbox WHERE job=? AND rowid<? AND receipt IS NULL
                                ORDER BY rowid LIMIT 1""", (row["job"], row["rowid"])).fetchone()
        if earlier:
            return {"outbox_id": outbox_id, "blocked_by": earlier["id"]}
        # Same receipt/idempotency state is retained; only the retry budget resets.
        db.execute("UPDATE outbox SET attempts=0,next_attempt_at=0 WHERE id=?", (outbox_id,))
    attempted = gateway.send(transport, outbox_id=outbox_id)
    with gateway.db() as db:
        row = db.execute("SELECT * FROM outbox WHERE id=?", (outbox_id,)).fetchone()
    return {"outbox_id": outbox_id, "attempted": attempted,
            "payload_type": json.loads(row["payload"]).get("type"),
            "delivered": row["receipt"] is not None,
            "authorization_changed": row["receipt"] == "authorization_changed",
            "error_type": row["error_type"], "error_operation": row["error_operation"],
            "api_error_code": row["api_error_code"]}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", required=True)
    parser.add_argument("--credentials")
    parser.add_argument("--outbox", required=True)
    args = parser.parse_args()
    os.umask(0o077)
    try:
        os.environ.update(load_config(args.config, args.credentials))
        path = Path(os.environ["GATEWAY_DB"])
        if not path.is_file():
            raise FileNotFoundError()
        try:
            lock = acquire(path)  # Refuse a simultaneous receiver/worker.
        except RuntimeError:
            print(json.dumps({"retry_state": "receiver_or_worker_running"}))
            return 1
        gateway = Gateway(path, directory_from_environment())
        import lark_oapi as lark
        client = (lark.Client.builder().app_id(os.environ["FEISHU_APP_ID"])
                  .app_secret(os.environ["FEISHU_APP_SECRET"])
                  .log_level(lark.LogLevel.ERROR).build())
        print(json.dumps(retry_once(gateway, Transport(client, gateway.files,
                             os.environ["FEISHU_APP_ID"], gateway), args.outbox), ensure_ascii=False))
        return 0
    except Exception as error:
        print(json.dumps({"retry_error_type": type(error).__name__}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
