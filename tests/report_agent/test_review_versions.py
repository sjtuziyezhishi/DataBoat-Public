import hashlib,json,tempfile,unittest
from pathlib import Path
from report_agent.review.versions import registered_review_candidate

class ReviewVersionsTests(unittest.TestCase):
 def test_candidate_requires_matching_actual_bytes(self):
  with tempfile.TemporaryDirectory() as d:
   root=Path(d);(root/'candidate.cpt').write_bytes(b'candidate')
   sha=hashlib.sha256(b'candidate').hexdigest()
   (root/'review-candidates.json').write_text(json.dumps({'balance':{'cpt_sha256':sha,'cpt_file':'candidate.cpt'}}))
   self.assertEqual(registered_review_candidate(root,'balance',sha),('balance',sha))
   self.assertIsNone(registered_review_candidate(root,'balance','0'*64))
   self.assertIsNone(registered_review_candidate(root,'unknown',sha))
   (root/'candidate.cpt').write_bytes(b'changed')
   self.assertIsNone(registered_review_candidate(root,'balance',sha))
 def test_escape_and_missing_registry_rejected(self):
  with tempfile.TemporaryDirectory() as d:
   root=Path(d)
   self.assertIsNone(registered_review_candidate(root,'balance','a'*64))
   (root/'review-candidates.json').write_text(json.dumps({'balance':{'cpt_sha256':'a'*64,'cpt_file':'../outside.cpt'}}))
   self.assertIsNone(registered_review_candidate(root,'balance','a'*64))
