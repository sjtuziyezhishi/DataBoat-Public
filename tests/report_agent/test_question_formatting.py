import unittest
from report_agent.review.site import _question_html
class QuestionFormattingTests(unittest.TestCase):
 def test_bold_code_and_newlines_are_rendered_without_html_injection(self):
  self.assertEqual(_question_html('** U8： ** `sail`\n<script>'),'<strong>U8：</strong> <code>sail</code><br>&lt;script&gt;')
