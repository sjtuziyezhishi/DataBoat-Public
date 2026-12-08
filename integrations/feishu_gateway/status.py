"""Private operator diagnostics and explicit delivery retry. Never reruns ask."""
import argparse
import json
import sqlite3


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", required=True)
    parser.add_argument("--job")
    parser.add_argument("--retry-delivery", help="Outbox ID to retry after fixing the cause")
    args = parser.parse_args()
    # mode=rw refuses accidental creation of a database at a misspelled path.
    from pathlib import Path
    path = Path(args.db).resolve()
    with sqlite3.connect(path.as_uri() + "?mode=rw", uri=True) as db:
        db.row_factory = sqlite3.Row
        if args.retry_delivery:
            cursor = db.execute("""UPDATE outbox SET attempts=0,next_attempt_at=0,error_type=NULL
                                   WHERE id=? AND receipt IS NULL""", (args.retry_delivery,))
            if cursor.rowcount != 1:
                parser.error("找不到待发送的出站记录")
        where = "WHERE j.id=?" if args.job else ""
        params = (args.job,) if args.job else ()
        columns = {row["name"] for row in db.execute("PRAGMA table_info(outbox)")}
        diagnostic_fields = ",".join("o." + name if name in columns else "NULL AS " + name
                                    for name in ("error_operation", "api_error_code"))
        jobs = db.execute(f"""SELECT j.id,j.state,j.phase,j.request_id,j.backend_session_id,j.error_type
                              FROM jobs j {where} ORDER BY j.rowid DESC LIMIT 50""", params).fetchall()
        outbox = db.execute(f"""SELECT o.id,o.job,o.attempts,o.next_attempt_at,o.receipt,o.error_type,
                                o.payload,{diagnostic_fields}
                                FROM outbox o JOIN jobs j ON j.id=o.job {where}
                                ORDER BY o.rowid DESC LIMIT 100""", params).fetchall()
        parts = db.execute(f"""SELECT p.outbox_id,p.part_index,p.receipt FROM outbox_parts p
                               JOIN outbox o ON o.id=p.outbox_id JOIN jobs j ON j.id=o.job {where}
                               ORDER BY o.rowid DESC,p.part_index LIMIT 200""", params).fetchall()
        delivery = []
        for row in outbox:
            item = dict(row)
            item["payload_type"] = json.loads(item.pop("payload")).get("type")
            delivery.append(item)
        print(json.dumps({"jobs": [dict(j) for j in jobs], "delivery": delivery,
                          "delivered_parts": [dict(p) for p in parts]},
                         ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
