import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from bridge import MockFiles, Pilot
from configuration import bridge_from_environment, directory_from_environment
from gateway import Actor, DemoDirectory, Gateway
from preflight import inspect
from task_api import Tasks


class DemoTest(unittest.TestCase):
    def test_demo_needs_no_person_directory_and_cannot_create_pilot_grant(self):
        with patch.dict(os.environ, {"FEISHU_APP_ID": "app", "FEISHU_TENANT_ID": "tenant",
                                     "BRIDGE_MODE": "demo"}, clear=True):
            directory = directory_from_environment()
            bridge = bridge_from_environment()
            self.assertIsInstance(bridge, MockFiles)
            grant = directory.resolve(Actor("tenant", "app", "user"))
            self.assertEqual(grant["role"], "demo")
            self.assertEqual(grant["company"], "MOCK_ORG")
            with self.assertRaises(PermissionError):
                Pilot.identity_args(None, grant)
            report = inspect()
            self.assertTrue(report["demo_ready"])
            self.assertNotIn("FEISHU_DIRECTORY", report["missing_environment"])
        with patch.dict(os.environ, {"BRIDGE_MODE": "pilot"}, clear=True):
            with self.assertRaises(KeyError):
                directory_from_environment()

    def test_demo_is_scoped_to_app_tenant_and_each_user(self):
        directory = DemoDirectory("tenant", "app")
        first = directory.resolve(Actor("tenant", "app", "one"))
        second = directory.resolve(Actor("tenant", "app", "two"))
        self.assertNotEqual(first["subject"], second["subject"])
        for actor in [Actor("other", "app", "one"), Actor("tenant", "other", "one")]:
            with self.assertRaises(PermissionError):
                directory.resolve(actor)

    def test_demo_ask_followup_cards_files_and_new_session(self):
        with tempfile.TemporaryDirectory() as folder:
            gateway = Gateway(Path(folder) / "demo.sqlite", DemoDirectory("tenant", "app"))
            actor = Actor("tenant", "app", "one")
            tasks = Tasks(gateway, actor)
            first = tasks.submit("查看销售数据", "one")
            gateway.work(MockFiles())
            first_result = tasks.get(first)
            self.assertIn("Mock", first_result["result"]["answer"])
            self.assertEqual(len(first_result["files"]), 2)
            followup = tasks.submit("那同比呢？", "two")
            gateway.work(MockFiles())
            followup_result = tasks.get(followup)
            self.assertEqual(first_result["session_id"], followup_result["session_id"])
            self.assertIn("那同比呢？", followup_result["result"]["answer"])
            suggestion = next(event for event in followup_result["events"] if event["type"] == "suggestion")
            confirmation = tasks.submit("", "three", token=suggestion["tokens"][0])
            gateway.work(MockFiles())
            self.assertIn("Mock · 演示确认回执", tasks.get(confirmation)["result"]["answer"])
            tasks.submit("/new", "four")
            new = tasks.submit("再看九月", "five")
            gateway.work(MockFiles())
            self.assertNotEqual(first_result["session_id"], tasks.get(new)["session_id"])
            with self.assertRaises(PermissionError):
                Tasks(gateway, Actor("tenant", "app", "two")).get(first)
