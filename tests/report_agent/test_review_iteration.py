import json
from tests.report_agent.test_review_site import ReviewSiteTests
from report_agent.review.iteration import prepare_iteration

class IterationTests(ReviewSiteTests):
 def test_source_edits_during_build_cannot_change_frozen_inputs(self):
  from unittest.mock import patch
  from report_agent.review.site import build_review_site
  self.path.write_text(json.dumps(self.config),encoding='utf8');original=(self.root/'first.png').read_bytes()
  def build_then_external_edit(config,output):
   result=build_review_site(config,output)
   (self.root/'first.png').write_bytes(b'changed while packaging')
   return result
  with patch('report_agent.review.iteration.build_review_site',side_effect=build_then_external_edit):
   prepare_iteration(self.path,self.root/'release',1)
  self.assertEqual((self.root/'release/inputs/first.png').read_bytes(),original)
  self.assertEqual((self.root/'release/site/sample/page-1.png').read_bytes(),original)
 def test_first_review_freezes_inputs_and_packages_without_feedback_store(self):
  self.path.write_text(json.dumps(self.config),encoding='utf8')
  result=prepare_iteration(self.path,self.root/'release',1,model_settings={'model':'synthetic'})
  self.assertTrue((self.root/'release/inputs/source.cpt').is_file())
  self.assertTrue((self.root/'release/review-site.tar.gz').is_file())
  self.assertIsNone(result['parent_cpt_sha256'])
  self.assertFalse(result['human_approved'])
  self.assertFalse(list((self.root/'release/site').rglob('*.sqlite*')))
  with self.assertRaises(ValueError):prepare_iteration(self.path,self.root/'release',2,parent_sha256='a'*64,feedback_refs=['source:reviews:3'])
 def test_followup_requires_parent_and_feedback_provenance(self):
  self.path.write_text(json.dumps(self.config),encoding='utf8')
  with self.assertRaises(ValueError):prepare_iteration(self.path,self.root/'bad',2)
  self.assertFalse((self.root/'bad').exists())
