from pathlib import Path
import json
from tests.report_agent.test_review_site import ReviewSiteTests
from report_agent.review.publication import build_registered_site
import unittest
class PublicationTests(ReviewSiteTests):
 def test_same_inputs_reuse_existing_publication(self):
  self.path.write_text(json.dumps(self.config),encoding='utf8')
  args=(self.root/'archive','report-1','Report')
  a=build_registered_site(self.path,self.root/'one',*args);b=build_registered_site(self.path,self.root/'two',*args)
  self.assertFalse(a['reused']);self.assertTrue(b['reused']);self.assertEqual(a['output'],b['output']);self.assertFalse((self.root/'two').exists())

 def test_exact_existing_site_can_be_registered_without_modification(self):
  self.build('existing')
  path=self.root/'existing/sample/index.html';before=path.read_bytes()
  a=build_registered_site(self.path,self.root/'existing',self.root/'archive','report-1','Report',True)
  b=build_registered_site(self.path,self.root/'unneeded',self.root/'archive','report-1','Report')
  self.assertTrue(b['reused']);self.assertEqual(before,path.read_bytes());self.assertFalse((self.root/'unneeded').exists())

 def test_existing_runtime_scope_is_preserved_but_wrong_candidate_rejected(self):
  self.build('existing');scope=self.root/'existing/delivery-scope.json';value=json.loads(scope.read_text());value['formal_review_paused']=False;scope.write_text(json.dumps(value))
  build_registered_site(self.path,self.root/'existing',self.root/'archive','report-1','Report',True)
  self.assertFalse(json.loads(scope.read_text())['formal_review_paused'])
  value['current_cpt_sha256']='bad';scope.write_text(json.dumps(value))
  with self.assertRaises(ValueError):build_registered_site(self.path,self.root/'other',self.root/'archive','report-1','Report')

 def test_existing_json_formatting_does_not_create_duplicate_publication(self):
  import hashlib
  self.build('existing');site=self.root/'existing';manifest=site/'build-manifest.json';value=json.loads(manifest.read_text())
  path=site/'review-candidates.json';content=json.loads(path.read_text());path.write_bytes(json.dumps(content,indent=4).replace('\n','\r\n').encode())
  value['files']['review-candidates.json']=hashlib.sha256(path.read_bytes()).hexdigest();manifest.write_text(json.dumps(value))
  before=path.read_bytes()
  build_registered_site(self.path,site,self.root/'archive','report-1','Report',True)
  result=build_registered_site(self.path,self.root/'duplicate',self.root/'archive','report-1','Report')
  self.assertTrue(result['reused']);self.assertEqual(before,path.read_bytes());self.assertFalse((self.root/'duplicate').exists())
