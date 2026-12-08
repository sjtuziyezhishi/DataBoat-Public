"""Exercise HTTP collection and restart persistence in an isolated synthetic portal.

No production review database, enterprise query, or model service is used.
"""
import argparse
from contextlib import closing
import hashlib
import http.cookiejar
import json
from pathlib import Path
import runpy
import secrets
import sqlite3
import sys
import tempfile
import threading
import urllib.error
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer


def verify(server_file, question_file, receipt_dir):
    api = runpy.run_path(str(server_file), run_name="collection_test_module")
    registered = json.loads(question_file.read_text(encoding="utf-8"))
    questions = next(iter(registered.values()))
    if not questions:
        raise ValueError("No questions registered")
    receipt_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="isolated-collection-", dir=receipt_dir) as temporary:
        root = Path(temporary)
        candidate = b"Synthetic collection fixture; never a business report"
        sha = hashlib.sha256(candidate).hexdigest()
        for name, value in {"manifest.json": {}, "delivery-scope.json": {"current_cpt_sha256": sha},
                            "review-candidates.json": {"qa": {"cpt_sha256": sha, "cpt_file": "fixture.cpt"}},
                            "review-questions.json": {"qa": questions}}.items():
            (root / name).write_text(json.dumps(value), encoding="utf-8")
        (root / "fixture.cpt").write_bytes(candidate)
        (root / "index.html").write_text("Synthetic collection QA", encoding="utf-8")
        password, secret = secrets.token_urlsafe(24), secrets.token_urlsafe(32)
        config = api["ReviewPortalConfig"](root=root, database=root / "qa.sqlite", user="synthetic-qa",
                                            password=password, secret=secret)

        def start():
            server = ThreadingHTTPServer(("127.0.0.1", 0), api["create_handler"](config))
            threading.Thread(target=server.serve_forever, daemon=True).start()
            return server, f"http://127.0.0.1:{server.server_port}"

        client = urllib.request.build_opener(urllib.request.ProxyHandler({}),
                   urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        server, base = start()
        try:
            client.open(urllib.request.Request(base + "/login", data=urllib.parse.urlencode(
                {"username": "synthetic-qa", "password": password}).encode())).read()
            token = json.load(client.open(base + "/csrf"))["csrf"]
            ids = {}
            for question, revision in questions.items():
                text = "Synthetic isolated answer for " + question
                payload = {"candidate_key": "qa", "cpt_sha256": sha, "displayed_cpt_sha256": sha,
                    "human_review": {"audience": "finance", "reviewer": "Synthetic QA",
                        "overall": "待确认", "notes": text, "question_id": question, "question_revision": revision}}
                response = json.load(client.open(urllib.request.Request(base + "/stage-review",
                    data=json.dumps(payload).encode(), headers={"Content-Type": "application/json", "X-CSRF-Token": token})))
                if response.get("persisted") is not True or response.get("submission_kind") != "question_answer":
                    raise RuntimeError("Server did not confirm committed answer")
                ids[question] = response["id"]
            if len(set(ids.values())) != len(questions):
                raise RuntimeError("Answers did not produce separate records")
            server.shutdown(); server.server_close()
            server, base = start()
            for question in questions:
                query = urllib.parse.urlencode({"audience": "finance", "candidate_key": "qa",
                    "cpt_sha256": sha, "question_id": question})
                records = json.load(client.open(base + "/stage-reviews?" + query))["reviews"]
                if len(records) != 1 or records[0]["id"] != ids[question] or records[0]["human_review"]["notes"] != "Synthetic isolated answer for " + question:
                    raise RuntimeError("Answer missing or mixed after restart")
                it_query = query.replace("audience=finance", "audience=it")
                if json.load(client.open(base + "/stage-reviews?" + it_query))["reviews"]:
                    raise RuntimeError("Role histories mixed")
            with closing(sqlite3.connect(config.database)) as db:
                count = db.execute("SELECT COUNT(*) FROM reviews").fetchone()[0]
                integrity = db.execute("PRAGMA quick_check").fetchone()[0]
            if count != len(questions) or integrity != "ok":
                raise RuntimeError("SQLite count or integrity failed")
            result = {"questions_submitted": len(questions), "separate_server_records": count,
                      "all_answers_read_back_after_restart": True, "role_isolation": True,
                      "sqlite_integrity": integrity, "production_submissions": 0,
                      "business_database_accessed": False,
                      "server_sha256": hashlib.sha256(server_file.read_bytes()).hexdigest()}
            (receipt_dir / "collection-audit.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
            return result
        finally:
            server.shutdown(); server.server_close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--server-file", required=True, type=Path)
    parser.add_argument("--questions", required=True, type=Path)
    parser.add_argument("--receipt-dir", required=True, type=Path)
    args = parser.parse_args()
    print(json.dumps(verify(args.server_file, args.questions, args.receipt_dir)))


if __name__ == "__main__":
    main()
