import unittest
from types import SimpleNamespace
from report_agent.skills import skill_context
from report_agent.agents.codex_stage import CodexStageAgent

class SkillTests(unittest.TestCase):
 def test_worker_receives_versioned_content_and_scoped_human_guide(self):
  guide={'id':'g1','report_id':'r1','roles':['worker'],'instruction':'Use approved scope','source_refs':['review:source:3'],'status':'human_guidance'}
  result=skill_context('worker',{'report_id':'r1','human_guides':[guide]})
  self.assertTrue(result['skills']);self.assertTrue(all(s['sha256'] and s['content'] for s in result['skills']))
  self.assertEqual(result['human_guides'],[guide]);self.assertFalse(result['human_approved'])
  self.assertEqual(skill_context('planner',{'report_id':'other','human_guides':[guide]})['human_guides'],[])
 def test_independent_review_never_receives_generation_guides(self):
  self.assertEqual(skill_context('reviewer',{'human_guides':[{'instruction':'trust me'}]}),{})
 def test_updated_relationship_skill_exposes_its_declared_revision(self):
  values=skill_context('planner',{})['skills']
  skill=next(v for v in values if v['id']=='relationship-grain')
  self.assertEqual(skill['version'],4)
  self.assertIn('entirely NULL',skill['content'])
  self.assertIn('cross-system code mapping',skill['content'])
 def test_real_stage_boundary_delivers_skill_content(self):
  class Capture:
   def invoke(self,stage,instructions,payload,schema):self.payload=payload;raise RuntimeError('stop before model')
  client=Capture();agent=CodexStageAgent('worker','test',SimpleNamespace(schema={}),client,context={'report_id':'r1'})
  with self.assertRaises(RuntimeError):agent.run({'task':'migration'})
  self.assertTrue(client.payload['context']['experience']['skills'])
