import json
import tempfile
import unittest
from pathlib import Path

from report_agent.evidence.index import EvidenceRecord, NormalizedEvidenceIndex


class EvidenceIndexTests(unittest.TestCase):
    def record(self, ref="schema:u9:AR"):
        return EvidenceRecord(
            ref, "u9", "AR", "应收", "", ("应收", "receivable"), (), "a" * 64
        )

    def test_hash_is_stable_and_sensitive_to_config(self):
        first = NormalizedEvidenceIndex(1, (self.record(),), {"u9": "a" * 64}, {"neighbors": 1})
        same = NormalizedEvidenceIndex(1, (self.record(),), {"u9": "a" * 64}, {"neighbors": 1})
        changed = NormalizedEvidenceIndex(1, (self.record(),), {"u9": "a" * 64}, {"neighbors": 0})
        self.assertEqual(first.index_hash, same.index_hash)
        self.assertNotEqual(first.index_hash, changed.index_hash)

    def test_rejects_duplicates_and_dangling_relations(self):
        with self.assertRaisesRegex(ValueError, "duplicate"):
            NormalizedEvidenceIndex(1, (self.record(), self.record()), {"u9": "a" * 64}, {})
        dangling = EvidenceRecord(
            "schema:u9:A", "u9", "A", "A", "", ("a",), ("schema:u9:missing",), "a" * 64
        )
        with self.assertRaisesRegex(ValueError, "dangling"):
            NormalizedEvidenceIndex(1, (dangling,), {"u9": "a" * 64}, {})

    def test_round_trip_verifies_stored_hash(self):
        index = NormalizedEvidenceIndex(1, (self.record(),), {"u9": "a" * 64}, {"neighbors": 1})
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "index.json"
            index.save(path)
            self.assertEqual(NormalizedEvidenceIndex.load(path), index)
            payload = json.loads(path.read_text(encoding="utf-8"))
            payload["index_hash"] = "0" * 64
            path.write_text(json.dumps(payload), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "hash"):
                NormalizedEvidenceIndex.load(path)


if __name__ == "__main__":
    unittest.main()
