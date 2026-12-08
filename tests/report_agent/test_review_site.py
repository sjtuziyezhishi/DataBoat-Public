"""Rebuildable review pages with synthetic, non-enterprise artifacts."""
from pathlib import Path
import hashlib
import json
import tempfile
import unittest

from report_agent.review.site import build_review_site


class ReviewSiteTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        (self.root / 'source.cpt').write_bytes(b'<SyntheticReport/>')
        (self.root / 'first.png').write_bytes(b'synthetic image fixture')
        self.config = {'title': 'Synthetic review', 'candidate_key': 'sample',
            'candidate_cpt': 'source.cpt', 'as_of': '2026-01-01',
            'questions': {'date': {'title': 'Which date?', 'current': 'Pending',
                'finance': 'Confirm event', 'it': 'Locate field', 'locations': ['Unconfirmed']}},
            'reports': [{'id': 'first', 'title': 'First report', 'screenshot': 'first.png', 'question_ids': ['date']},
                        {'id': 'second', 'title': 'Second report', 'screenshot': 'first.png', 'question_ids': ['date']}]}
        self.path = self.root / 'config.json'

    def tearDown(self):
        self.temp.cleanup()

    def build(self, name='output'):
        self.path.write_text(json.dumps(self.config), encoding='utf8')
        return build_review_site(self.path, self.root / name)

    def test_one_form_for_repeated_question_and_bound_candidate(self):
        result = self.build()
        page = (self.root/'output/sample/index.html').read_text(encoding='utf8')
        self.assertEqual(page.count('class="question-answer"'), 1)
        self.assertEqual(page.count('class="question-reference"'), 1)
        self.assertIn('data-question-id="date"', page)
        self.assertNotIn('/live-report', page)
        self.assertIn('id="whole-report-review"',page)
        self.assertIn('确认整份报表完全正确',page)
        self.assertLess(page.index('id="software-download"'),page.index('id="whole-report-review"'))
        sha = hashlib.sha256((self.root/'source.cpt').read_bytes()).hexdigest()
        self.assertEqual(result['candidate_sha256'], sha)
        self.assertEqual(json.loads((self.root/'output/review-candidates.json').read_text())['sample']['cpt_sha256'], sha)
        registry=json.loads((self.root/'output/review-questions.json').read_text())
        self.assertEqual(set(registry['sample']), {'date'})
        self.assertTrue((self.root/'output/sample/question_answers.js').exists())
        self.assertFalse((self.root/'output/reviews.sqlite').exists())

    def test_question_text_change_changes_revision_not_candidate_identity(self):
        self.build()
        first=json.loads((self.root/'output/review-questions.json').read_text())
        self.config['questions']['date']['finance']='Changed business question'
        self.build('next')
        second=json.loads((self.root/'next/review-questions.json').read_text())
        self.assertNotEqual(first,second)

    def test_reject_escape_unknown_question_and_existing_output(self):
        self.build()
        with self.assertRaises(ValueError):self.build()
        self.config['candidate_cpt']='../private.cpt'
        with self.assertRaises(ValueError):self.build('escape')
        self.config['candidate_cpt']='source.cpt'
        self.config['reports'][0]['question_ids']=['unknown']
        with self.assertRaises(ValueError):self.build('unknown')

    def test_escape_text_and_explicit_live_entry(self):
        self.config['questions']['date']['current']='<script>untrusted</script>'
        self.config['native_template']='review/sample.cpt'
        self.build()
        page=(self.root/'output/sample/index.html').read_text(encoding='utf8')
        self.assertIn('&lt;script&gt;',page)
        self.assertEqual(page.count('href="/live-report"'),1)

    def test_pending_preview_does_not_publish_a_fake_screenshot(self):
        self.config['reports'][1].pop('screenshot')
        self.config['reports'][1]['preview_status']='pending'
        self.build()
        page=(self.root/'output/sample/index.html').read_text(encoding='utf8')
        self.assertIn('本页原生预览尚未完成',page)
        self.assertEqual(page.count('<img '),1)
        self.assertEqual(page.count('class="question-answer"'),1)


if __name__=='__main__':unittest.main()
