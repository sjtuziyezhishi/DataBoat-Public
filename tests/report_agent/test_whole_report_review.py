import hashlib,json,sqlite3,urllib.request,urllib.error,unittest
from contextlib import closing
from tests.report_agent import test_review_portal as fixtures


class WholeReportTests(unittest.TestCase):
    def setUp(self):
        fixtures.ReviewPortalTests.setUp(self)
        raw=b'Synthetic whole CPT';self.sha=hashlib.sha256(raw).hexdigest()
        (self.root/'candidate.cpt').write_bytes(raw)
        (self.root/'review-candidates.json').write_text(json.dumps({'whole':{'cpt_sha256':self.sha,'cpt_file':'candidate.cpt','whole_report_review':True}}))

    def tearDown(self):fixtures.ReviewPortalTests.tearDown(self)

    def final(self,role='finance',overall='确认完全正确',notes='',reviewed=True,**extra):
        review={'audience':role,'reviewer':'Synthetic final reviewer','review_kind':'whole_report',
                'overall':overall,'notes':notes,'reviewed_entire_cpt':reviewed,**extra}
        req=urllib.request.Request(self.base+'/stage-review',data=json.dumps({'candidate_key':'whole',
            'cpt_sha256':self.sha,'displayed_cpt_sha256':self.sha,'human_review':review}).encode(),
            headers={'Content-Type':'application/json','X-CSRF-Token':self.token})
        try:
            with self.client.open(req) as response:return response.status,json.load(response)
        except urllib.error.HTTPError as error:return error.code,json.load(error)

    def history(self,role):
        return json.load(self.client.open(self.base+'/stage-reviews?audience='+role+'&candidate_key=whole&cpt_sha256='+self.sha+'&review_kind=whole_report'))['reviews']

    def test_roles_save_independently_and_rejections_need_reasons(self):
        self.assertEqual(self.final(overall='仍有问题',notes=' ')[0],400)
        self.assertEqual(self.final(reviewed=False)[0],400)
        self.assertEqual(self.final(question_id='date')[0],400)
        code,yes=self.final();self.assertEqual(code,200)
        self.assertEqual(yes['submission_kind'],'whole_report_review');self.assertTrue(yes['persisted'])
        self.assertEqual(self.history('it'),[])
        code,no=self.final('it','仍有问题','第三页数量与实际台账不符',False)
        self.assertEqual(code,200)
        self.assertEqual(self.history('finance')[0]['id'],yes['id'])
        self.assertEqual(self.history('it')[0]['id'],no['id'])
        self.assertFalse(yes['automatic_approval'])
        with closing(sqlite3.connect(self.config.database)) as db:
            payload=json.loads(db.execute('SELECT payload FROM reviews WHERE id=?',(yes['id'],)).fetchone()[0])
        self.assertEqual(payload['scope'],'本轮完整CPT及全部子表；仅代表该角色意见')

    def test_legacy_candidates_cannot_be_silently_promoted(self):
        p=self.root/'review-candidates.json';registry=json.loads(p.read_text());del registry['whole']['whole_report_review'];p.write_text(json.dumps(registry))
        self.assertEqual(self.final()[0],400)
