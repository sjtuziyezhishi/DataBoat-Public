import copy
import hashlib
import json
import sys
import types
import unittest
from unittest.mock import Mock, patch

from backend_exports import export_request_tables


class BackendExportsTest(unittest.TestCase):
    def setUp(self):
        self.rows = [[0, None, ""], ["含逗号,与换行\n", "😀", "原文"]]
        columns = ["A", "B", ""]
        digest = hashlib.sha256("".join(json.dumps(row, ensure_ascii=False) + "\n"
                                       for row in self.rows).encode()).hexdigest()
        self.artifact = dict(id="owned-file", complete=True, sha256=digest,
                             columns=columns, total_rows=2, metadata_path="/backend-private/metadata")
        self.result = dict(request_id="request", session_id="session", result_released=True)
        self.grant = dict(subject="subject", org_code="DEMO01", department_id="pilot",
                          role="employee", data_scope="company")
        self.record = dict(session_id="session", role="employee", data_scope="company", result_released=True,
                           queries=[{"id": "q1", "result": {"artifact": self.artifact}}])
        self.table = dict(artifact=self.artifact, columns=columns, rows=self.rows, returned_rows=2,
                          total_rows=2, offset=0, truncated=False)
        self.memory = Mock()
        self.memory.find_request.return_value = self.record
        context = types.ModuleType("wenshu.v2.context")
        context.identity = Mock(return_value=self.grant)
        context.Memory = Mock(return_value=self.memory)
        files = types.ModuleType("wenshu.v2.result_files")
        files.read = Mock(return_value=self.table)
        self.read = files.read
        self.modules = {
            "wenshu": types.ModuleType("wenshu"), "wenshu.v2": types.ModuleType("wenshu.v2"),
            "wenshu.v2.context": context, "wenshu.v2.result_files": files,
        }

    def export(self):
        events = []
        with patch.dict(sys.modules, self.modules):
            export_request_tables(self.result, {"subject": "subject", "department_id": "pilot"}, events.append)
        return events

    def test_owned_file_reads_backend_api_and_filters_private_paths(self):
        events = self.export()
        self.memory.load.assert_called_once_with("session", self.grant)
        self.memory.find_request.assert_called_once_with("request", self.grant)
        self.read.assert_called_once_with(self.artifact, self.grant, offset=0, limit=None)
        self.assertEqual(events[0]["rows"], self.rows)
        self.assertEqual(events[0]["type"], "table_export")
        self.assertNotIn("metadata_path", json.dumps(events))
        self.assertNotIn("/backend-private", json.dumps(events))

    def test_other_session_or_role_fails_before_file_read(self):
        for field, value in [("session_id", "other"), ("role", "admin"), ("data_scope", "all_data")]:
            with self.subTest(field=field):
                original = self.record[field]
                self.record[field] = value
                events = self.export()
                self.assertEqual([event["type"] for event in events], ["notice"])
                self.read.assert_not_called()
                self.record[field] = original

    def test_preview_truncation_corruption_and_row_mismatch_reject_export(self):
        for mutation in [
            {"truncated": True}, {"rows": [[1, None, ""]]},
            {"returned_rows": 1}, {"offset": 1},
        ]:
            with self.subTest(mutation=mutation):
                self.read.return_value = {**self.table, **mutation}
                self.assertEqual([e["type"] for e in self.export()], ["notice"])

    def test_only_backend_query_results_are_considered_and_exclusions_are_honored(self):
        self.record["tool_outcomes"] = [{"arguments": {"artifact": {"metadata_path": "/arbitrary"}}}]
        self.record["research_handoff"] = dict(evidence_query_ids=["q1"],
                                              excluded_queries=[{"query_id": "q1"}])
        self.assertEqual(self.export(), [])
        self.read.assert_not_called()

    def test_one_failed_file_preserves_other_files_without_leaking_exception(self):
        second = copy.deepcopy(self.artifact)
        second["id"] = "second-file"
        self.record["queries"].append(dict(id="q2", result={"artifact": second}))
        self.read.side_effect = [OSError("private-key /private/path"), {**self.table, "artifact": second}]
        events = self.export()
        self.assertEqual([e["type"] for e in events], ["notice", "table_export"])
        self.assertNotIn("private-key", json.dumps(events))

    def test_unreleased_response_does_not_load_private_records(self):
        self.result["result_released"] = False
        self.assertEqual(self.export(), [])
        self.memory.load.assert_not_called()
        self.read.assert_not_called()


    def test_reused_query_ids_do_not_collide_with_current_query_ids(self):
        second = copy.deepcopy(self.artifact)
        second["id"] = "reused-file"
        self.record["reused_queries"] = {"previous-request:q1": {"id": "q1", "result": {"artifact": second}}}
        self.record["research_handoff"] = dict(evidence_query_ids=["q1"])
        self.assertEqual(len(self.export()), 1)
        self.read.assert_called_once_with(self.artifact, self.grant, offset=0, limit=None)
        self.read.reset_mock()
        self.record["queries"] = []
        self.record["research_handoff"] = None
        self.read.return_value = {**self.table, "artifact": second}
        events = self.export()
        self.assertEqual(events[0]["query_id"], "previous-request:q1")
        self.read.assert_called_once_with(second, self.grant, offset=0, limit=None)
