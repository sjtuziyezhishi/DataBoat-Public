import unittest
import tempfile
from pathlib import Path

from bridge import Mock
from gateway import Actor
from mock_demo import ACTOR, setup
from task_api import Tasks


class TaskAccessTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.gateway = setup(Path(temporary.name))

    def test_task_owner_cursor_and_private_result(self):
        tasks = Tasks(self.gateway, ACTOR)
        job = tasks.submit("那同比呢", "one")
        self.assertEqual(job, tasks.submit("那同比呢", "one"))
        self.gateway.work(Mock())
        first = tasks.get(job)
        self.assertEqual(first["state"], "done")
        self.assertEqual(tasks.get(job, first["cursor"])["events"], [])
        stranger = Tasks(self.gateway, Actor(ACTOR.tenant, ACTOR.app, "other"))
        with self.assertRaises(PermissionError):
            stranger.get(job)
        with self.gateway.db() as db:
            db.execute("UPDATE jobs SET result=? WHERE id=?",
                       ('{"answer":"ok","diagnostic":{"sql":"private"},"path":"/private"}', job))
        self.assertEqual(tasks.get(job)["result"], {"answer": "ok"})


if __name__ == "__main__":
    unittest.main()
