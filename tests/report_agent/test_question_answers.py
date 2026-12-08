"""Independent answers use real HTTP and a temporary server-side SQLite file."""
import json
import sqlite3
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

from .test_review_portal import ReviewPortalTests
from report_agent.review.portal import create_handler


class QuestionAnswerTests(ReviewPortalTests):
    def setUp(self):
        super().setUp()
        self.registry = {"original-live": {"q-date": "revision-date", "q-balance": "revision-balance"}}
        (self.root / "review-questions.json").write_text(json.dumps(self.registry))

    def answer(self, question="q-date", text="Independent answer", revision=None):
        payload = {"cpt_sha256": self.sha, "displayed_cpt_sha256": self.sha,
                   "human_review": {"audience": "finance", "reviewer": "Synthetic QA",
                                    "overall": "待确认", "notes": text,
                                    "question_id": question,
                                    "question_revision": revision or self.registry["original-live"].get(question, "unknown")}}
        request = urllib.request.Request(self.base + "/stage-review", data=json.dumps(payload).encode(),
                                        headers={"Content-Type": "application/json", "X-CSRF-Token": self.token})
        try:
            response = self.client.open(request)
            return response.status, json.load(response)
        except urllib.error.HTTPError as error:
            return error.code, json.load(error)

    def saved(self, question, role="finance"):
        url = self.base + f"/stage-reviews?audience={role}&cpt_sha256={self.sha}&question_id={question}"
        return json.load(self.client.open(url))["reviews"]

    def test_answers_are_separate_and_survive_server_restart(self):
        first = self.answer(text="Date answer")
        self.assertEqual(first[0], 200)
        self.assertEqual(first[1]["submission_kind"], "question_answer")
        self.assertEqual(self.answer("q-balance", "Balance answer")[0], 200)
        self.assertEqual([x["human_review"]["notes"] for x in self.saved("q-date")], ["Date answer"])
        self.assertEqual(self.saved("q-date", "it"), [])
        self.server.shutdown(); self.server.server_close()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), create_handler(self.config))
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        self.assertEqual(self.saved("q-balance")[0]["human_review"]["notes"], "Balance answer")
        with sqlite3.connect(self.config.database) as database:
            self.assertEqual(database.execute("SELECT COUNT(*) FROM reviews").fetchone()[0], 2)

    def test_unknown_changed_or_empty_answers_are_not_accepted(self):
        self.assertEqual(self.answer("invented-question")[0], 400)
        self.assertEqual(self.answer(revision="old-question-text")[0], 400)
        self.assertEqual(self.answer(text="   ")[0], 400)
        self.assertEqual(self.saved("q-date"), [])

    def test_many_other_answers_do_not_hide_this_question(self):
        self.assertEqual(self.answer(text="Keep this date answer")[0], 200)
        for i in range(22):
            self.assertEqual(self.answer("q-balance", f"Balance revision {i}")[0], 200)
        self.assertEqual(self.saved("q-date")[0]["human_review"]["notes"], "Keep this date answer")
