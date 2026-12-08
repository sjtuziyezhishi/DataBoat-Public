import hashlib
import json
from copy import deepcopy
from tests.report_agent.test_review_site import ReviewSiteTests
from report_agent.review.iteration import prepare_iteration


class FeedbackResolutionTests(ReviewSiteTests):
    def setUp(self):
        super().setUp()
        self.config['report_id'] = 'synthetic-report'
        self.path.write_text(json.dumps(self.config), encoding='utf8')
        self.sha = hashlib.sha256((self.root/'source.cpt').read_bytes()).hexdigest()
        record = {'report_id':'synthetic-report','source_id':'source','table':'reviews',
                  'source_record_id':3,'original':{'id':3,'payload':json.dumps({'reviewer':'Finance', 'note':'Use confirmation date', 'question_id':'old-date'})}}
        self.file('record.json', record)
        (self.root/'archive/records').mkdir(parents=True)
        (self.root/'archive/report.json').write_text(json.dumps({'report_id':'synthetic-report'}),encoding='utf8')
        (self.root/'archive/records/3.json').write_bytes((self.root/'record.json').read_bytes())
        self.file('verification.json', {'candidate_sha256':self.sha,'status':'passed','scope':['confirmation-date']})
        (self.root/'query.sql').write_text('SELECT TOP 1 confirmation_date FROM synthetic', encoding='utf8')
        self.ledger={'report_id':'synthetic-report','parent_sha256':'a'*64,'candidate_sha256':self.sha,'entries':[
            {'feedback_ref':'source:reviews:3','source':self.ref('record.json'),'instruction':'Use confirmation date',
             'status':'applied','note':'SQL updated and checked','changes':[self.ref('query.sql')],
             'verification':[self.ref('verification.json')],'question_ids':[]}]}
        self.file('inventory.json',{'report_id':'synthetic-report','business_refs':['source:reviews:3']})
        self.ledger['inventory']=self.ref('inventory.json')

    def file(self, name, value):
        (self.root/name).write_text(json.dumps(value), encoding='utf8')

    def ref(self, name):
        return {'path':name,'sha256':hashlib.sha256((self.root/name).read_bytes()).hexdigest()}

    def publish(self, ledger=None):
        self.file('resolution.json', ledger or self.ledger)
        return prepare_iteration(self.path,self.root/'next',2,parent_sha256='a'*64,
                                 feedback_refs=[e['feedback_ref'] for e in (ledger or self.ledger)['entries']],
                                 feedback_resolution=self.root/'resolution.json',feedback_archive=self.root/'archive')

    def test_followup_without_resolution_is_rejected(self):
        with self.assertRaisesRegex(ValueError, 'resolution'):
            prepare_iteration(self.path,self.root/'next',2,parent_sha256='a'*64,feedback_refs=['source:reviews:3'])
        self.assertFalse((self.root/'next').exists())

    def test_applied_rule_cannot_be_reasked(self):
        with self.assertRaisesRegex(ValueError, 'question'):
            self.publish()

    def test_resolved_feedback_freezes_evidence_and_has_no_new_form(self):
        self.config['questions']={}
        for report in self.config['reports']:report['question_ids']=[]
        self.path.write_text(json.dumps(self.config), encoding='utf8')
        result=self.publish()
        self.assertEqual(result['feedback_resolution']['counts']['applied'],1)
        self.assertTrue((self.root/'next/feedback/record.json').exists())
        self.assertTrue((self.root/'next/feedback/query.sql').exists())
        page=(self.root/'next/site/sample/index.html').read_text(encoding='utf8')
        self.assertNotIn('class="question-answer"',page)
        self.assertIn('id="feedback-implementation"',page)
        self.assertLess(page.index('<header>'), page.index('id="feedback-implementation"'))
        self.assertLess(page.index('id="reports"'), page.index('id="feedback-implementation"'))
        self.assertIn('<details><summary>展开一审意见落实记录',page)
        self.assertIn('Use confirmation date',page)
        self.assertIn('SQL updated and checked',page)
        self.assertNotIn('Finance',page)

    def test_engineering_pending_cannot_be_pushed_back_to_reviewer(self):
        ledger=deepcopy(self.ledger);item=ledger['entries'][0]
        item.update(status='engineering_pending',question_ids=['date'],changes=[],verification=[])
        with self.assertRaisesRegex(ValueError,'question'):
            self.publish(ledger)

    def test_only_specific_clarification_may_create_followup_question(self):
        ledger=deepcopy(self.ledger);item=ledger['entries'][0]
        item.update(status='clarification',question_ids=['date'],clarification_kind='new_business_decision',
                    note='Original accepted event is absent for imported opening balances; choose an alternative event')
        result=self.publish(ledger)
        self.assertEqual(result['feedback_resolution']['counts']['clarification'],1)

    def test_missing_evidence_changed_hash_wrong_scope_and_test_record_fail(self):
        variants=[]
        bad=deepcopy(self.ledger);bad['entries'][0]['verification']=[];variants.append(bad)
        bad=deepcopy(self.ledger);bad['entries'][0]['changes'][0]['sha256']='0'*64;variants.append(bad)
        bad=deepcopy(self.ledger);bad['report_id']='other';variants.append(bad)
        for ledger in variants:
            with self.subTest(ledger=ledger),self.assertRaises(ValueError):self.publish(ledger)
        self.file('record.json',{'report_id':'synthetic-report','source_id':'source','table':'reviews','source_record_id':3,
                                 'original':{'id':3,'payload':json.dumps({'reviewer':'SYSTEM_TEST'})}})
        self.ledger['entries'][0]['source']=self.ref('record.json')
        with self.assertRaisesRegex(ValueError,'test'):
            self.publish()

    def test_omitted_original_answer_cannot_be_hidden_by_rewriting_inventory(self):
        extra=json.loads((self.root/'record.json').read_text(encoding='utf8'));extra['source_record_id']=4
        (self.root/'archive/records/4.json').write_text(json.dumps(extra),encoding='utf8')
        with self.assertRaisesRegex(ValueError,'archive'):
            self.publish()

    def test_superseded_cycle_is_rejected(self):
        record=json.loads((self.root/'record.json').read_text(encoding='utf8'));record['source_record_id']=4
        self.file('record4.json',record);(self.root/'archive/records/4.json').write_bytes((self.root/'record4.json').read_bytes())
        self.file('inventory.json',{'report_id':'synthetic-report','business_refs':['source:reviews:3','source:reviews:4']})
        ledger=deepcopy(self.ledger);ledger['inventory']=self.ref('inventory.json');first=ledger['entries'][0]
        first.update(status='superseded',superseded_by='source:reviews:4',question_ids=[],changes=[],verification=[])
        second=deepcopy(first);second.update(feedback_ref='source:reviews:4',source=self.ref('record4.json'),superseded_by='source:reviews:3')
        ledger['entries'].append(second)
        with self.assertRaisesRegex(ValueError,'cycle'):self.publish(ledger)
