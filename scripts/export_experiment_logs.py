"""Export durable experiment measurements from the runtime SQLite database."""

import argparse
import csv
import sqlite3
from pathlib import Path


TABLES = {
    "message_runs": "SELECT * FROM message_runs ORDER BY id",
    "api_calls": "SELECT * FROM api_calls ORDER BY id",
    "requests": "SELECT * FROM requests ORDER BY created_at,event_id",
    "traces": "SELECT * FROM traces ORDER BY id",
}


def export(db_path, out_dir):
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(f"file:{Path(db_path).resolve().as_posix()}?mode=ro", uri=True)
    try:
        for name, query in TABLES.items():
            cursor = connection.execute(query)
            with (out_dir / f"{name}.csv").open("w", encoding="utf-8-sig", newline="") as stream:
                writer = csv.writer(stream)
                writer.writerow([column[0] for column in cursor.description])
                writer.writerows(cursor)
    finally:
        connection.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, help="Runtime SQLite database")
    parser.add_argument("--out", required=True, help="Private output directory")
    args = parser.parse_args()
    export(args.db, args.out)
