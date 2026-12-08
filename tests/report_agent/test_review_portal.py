"""Human-review persistence tests using only synthetic local artifacts."""
from contextlib import closing
import http.cookiejar
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

from report_agent.review.portal import ReviewPortalConfig, create_handler
from http.server import ThreadingHTTPServer


class ReviewPortalTests(unittest.TestCase):
    def test_login_uses_current_site_title_and_escapes_markup(self):
        (self.root / 'build-manifest.json').write_text(
            json.dumps({'title': 'Inventory <review>'}), encoding='utf8')
        text = self.client.open(self.base + '/login').read().decode()
        self.assertIn('Inventory &lt;review&gt;', text)
        self.assertNotIn('M1 公司审核', text)

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.sha = "a" * 64
        (self.root / "index.html").write_text("synthetic portal")
        (self.root / "manifest.json").write_text("{}")
        (self.root / "delivery-scope.json").write_text(json.dumps({"current_cpt_sha256": self.sha}))
        self.config = ReviewPortalConfig(
            root=self.root, database=self.root / "reviews.sqlite",
            user="fixture-user", password="fixture-password", secret="fixture-session-secret",
        )
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), create_handler(self.config))
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        self.client = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()),
        )
        self.client.open(urllib.request.Request(
            self.base + "/login", data=b"username=fixture-user&password=fixture-password",
        )).read()
        self.token = json.load(self.client.open(self.base + "/csrf"))["csrf"]

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.temporary.cleanup()

    def submit(self, *, displayed=None, role="finance", token=None, candidate_key=None):
        request = urllib.request.Request(
            self.base + "/stage-review",
            data=json.dumps({
                "candidate_key": candidate_key,
                "cpt_sha256": self.sha,
                "displayed_cpt_sha256": displayed or self.sha,
                "human_review": {
                    "audience": role, "reviewer": "Synthetic reviewer",
                    "overall": "通过已有部分", "notes": "Available values checked",
                    "supplemental_answers": {"missing-source": "Keep missing data separate"},
                },
            }).encode(),
            headers={"Content-Type": "application/json", "X-CSRF-Token": token or self.token},
        )
        try:
            with self.client.open(request) as response:
                return response.status, json.load(response)
        except urllib.error.HTTPError as error:
            return error.code, json.load(error)

    def test_saved_review_and_supplement_survive_reopening_database(self):
        self.assertEqual(self.submit()[0], 200)
        with closing(sqlite3.connect(self.config.database)) as database:
            row = database.execute("SELECT cpt_sha256,payload FROM reviews").fetchone()
        self.assertEqual(row[0], self.sha)
        self.assertEqual(json.loads(row[1])["supplemental_answers"]["missing-source"], "Keep missing data separate")
        with self.client.open(self.base + "/stage-reviews?audience=finance&cpt_sha256=" + self.sha) as response:
            records = json.load(response)["reviews"]
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["human_review"]["notes"], "Available values checked")
        with self.client.open(self.base + "/stage-reviews?audience=it&cpt_sha256=" + self.sha) as response:
            self.assertEqual(json.load(response)["reviews"], [])

    def test_registered_candidate_is_saved_separately(self):
        import hashlib
        payload=b"synthetic candidate"
        self.sha=hashlib.sha256(payload).hexdigest()
        (self.root/"candidate.cpt").write_bytes(payload)
        (self.root/"review-candidates.json").write_text(json.dumps({"balance":{"cpt_sha256":self.sha,"cpt_file":"candidate.cpt"}}))
        self.assertEqual(self.submit(candidate_key="balance")[0],200)
        url=self.base+"/stage-reviews?audience=finance&candidate_key=balance&cpt_sha256="+self.sha
        records=json.load(self.client.open(url))["reviews"]
        self.assertEqual(len(records),1)
        other=self.base+"/stage-reviews?audience=it&candidate_key=balance&cpt_sha256="+self.sha
        self.assertEqual(json.load(self.client.open(other))["reviews"],[])
        self.server.shutdown();self.server.server_close()
        self.server=ThreadingHTTPServer(("127.0.0.1",0),create_handler(self.config))
        threading.Thread(target=self.server.serve_forever,daemon=True).start()
        self.base=f"http://127.0.0.1:{self.server.server_port}"
        records=json.load(self.client.open(self.base+"/stage-reviews?audience=finance&candidate_key=balance&cpt_sha256="+self.sha))["reviews"]
        self.assertEqual(len(records),1)

        with closing(sqlite3.connect(self.config.database)) as db:
            self.assertEqual(db.execute("SELECT candidate FROM reviews").fetchone()[0],"balance")
        self.assertEqual(self.submit(candidate_key="unknown")[0],400)
        (self.root/"candidate.cpt").write_bytes(b"replaced")
        self.assertEqual(self.submit(candidate_key="balance")[0],400)

    def test_stale_display_or_invalid_token_cannot_create_review(self):
        self.assertEqual(self.submit(displayed="b" * 64)[0], 400)
        self.assertEqual(self.submit(token="invalid-token")[0], 403)
        self.assertEqual(self.submit(role="unsupported")[0], 400)
        with closing(sqlite3.connect(self.config.database)) as database:
            self.assertEqual(database.execute("SELECT COUNT(*) FROM reviews").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
