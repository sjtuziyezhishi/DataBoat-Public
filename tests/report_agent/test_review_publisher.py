import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from report_agent.review.publisher import publish


class PublisherTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        (self.root/'candidate.cpt').write_bytes(b'<Synthetic/>')
        config = {'report_id':'synthetic','title':'Synthetic review','candidate_key':'synthetic-r1',
                  'candidate_cpt':'candidate.cpt','as_of':'2026-01-01','questions':{},
                  'reports':[{'id':'one','title':'One','preview_status':'pending','question_ids':[]}]}
        self.write('config.json',config)
        self.database=self.root/'opinions.sqlite3'
        with sqlite3.connect(self.database) as db:
            db.execute('CREATE TABLE retained(answer TEXT)')
            db.execute('INSERT INTO retained VALUES (?)',('keep this answer',))
        self.write('runtime.json',{'REVIEW_DB':'opinions.sqlite3','REVIEW_USER':'synthetic',
                                  'REVIEW_PASSWORD':'private-password-fixture','REVIEW_SECRET':'private-secret-fixture'})
        self.job={'config':'config.json','output':'release','runtime_config':'runtime.json','iteration':1,'port':18761}
        self.write('job.json',self.job)

    def write(self,name,value):
        (self.root/name).write_text(json.dumps(value),encoding='utf8')

    def tearDown(self):self.temp.cleanup()

    def test_publish_freezes_package_private_runtime_and_backup_without_changing_answers(self):
        receipt=publish(self.root/'job.json')
        release=self.root/'release'
        self.assertTrue((release/'release/app/server.py').exists())
        runtime=json.loads((release/'private/runtime.json').read_text())
        self.assertEqual(runtime['REVIEW_DB'],str(self.database.resolve()))
        self.assertEqual(runtime['REVIEW_ROOT'],str((release/'release/site').resolve()))
        self.assertEqual(receipt['candidate_sha256'],hashlib.sha256(b'<Synthetic/>').hexdigest())
        self.assertFalse(receipt['service_started'])
        self.assertFalse(receipt['business_database_accessed'])
        for path in (release/'release').rglob('*'):
            if path.is_file():self.assertNotIn(b'private-password-fixture',path.read_bytes())
        self.assertNotIn('private-password-fixture',(release/'deployment.json').read_text())
        for path in [self.database,release/'private/previous-opinions.sqlite3']:
            with sqlite3.connect(path) as db:self.assertEqual(db.execute('SELECT answer FROM retained').fetchone()[0],'keep this answer')
        with self.assertRaisesRegex(ValueError,'exists'):publish(self.root/'job.json')

    def test_followup_requires_real_feedback_before_creating_output(self):
        self.job['iteration']=2;self.write('job.json',self.job)
        with self.assertRaisesRegex(ValueError,'feedback'):publish(self.root/'job.json')
        self.assertFalse((self.root/'release').exists())

    def test_private_database_and_credentials_cannot_be_inside_site(self):
        cfg=json.loads((self.root/'runtime.json').read_text());cfg['REVIEW_DB']='release/release/site/opinions.sqlite3'
        self.write('runtime.json',cfg)
        with self.assertRaisesRegex(ValueError,'outside'):publish(self.root/'job.json')
        self.assertFalse((self.root/'release').exists())

    def test_rejects_unknown_job_fields_and_invalid_port_or_round(self):
        for field,value in [('password','do-not-accept'),('port',True),('iteration',0)]:
            job={**self.job,field:value};self.write('job.json',job)
            with self.subTest(field=field),self.assertRaises(ValueError):publish(self.root/'job.json')
        self.assertFalse((self.root/'release').exists())

    def test_native_preview_requires_private_credentials(self):
        cfg=json.loads((self.root/'config.json').read_text());cfg['native_template']='synthetic.cpt'
        self.write('config.json',cfg)
        with self.assertRaisesRegex(ValueError,'FineReport'):publish(self.root/'job.json')
        self.assertFalse((self.root/'release').exists())

    def test_example_credentials_are_not_accepted_as_a_real_deployment(self):
        runtime=json.loads((self.root/'runtime.json').read_text())
        runtime['REVIEW_PASSWORD']='REPLACE_WITH_PRIVATE_PASSWORD';self.write('runtime.json',runtime)
        with self.assertRaisesRegex(ValueError,'placeholder'):publish(self.root/'job.json')
        self.assertFalse((self.root/'release').exists())

    def test_standard_publisher_does_not_allow_report_id_omission(self):
        cfg=json.loads((self.root/'config.json').read_text());del cfg['report_id'];self.write('config.json',cfg)
        with self.assertRaisesRegex(ValueError,'report_id'):publish(self.root/'job.json')

    def test_another_report_cannot_reuse_the_registered_opinion_database(self):
        publish(self.root/'job.json')
        cfg=json.loads((self.root/'config.json').read_text());cfg['report_id']='different-report'
        self.write('config.json',cfg);self.job['output']='other-release';self.write('job.json',self.job)
        with self.assertRaisesRegex(ValueError,'another report'):publish(self.root/'job.json')
        self.assertFalse((self.root/'other-release').exists())

    def test_round_two_and_three_still_use_independent_feedback_gate(self):
        record={'report_id':'synthetic','source_id':'source','table':'reviews','source_record_id':1,
                'original':{'cpt_sha256':'a'*64,'payload':json.dumps({'reviewer':'synthetic reviewer','notes':'Use signed date'})}}
        (self.root/'archive/records').mkdir(parents=True)
        self.write('archive/report.json',{'report_id':'synthetic'})
        self.write('archive/records/1.json',record);self.write('source.json',record)
        digest=lambda name:hashlib.sha256((self.root/name).read_bytes()).hexdigest()
        ref=lambda name:{'path':name,'sha256':digest(name)}
        self.write('inventory.json',{'report_id':'synthetic','business_refs':['source:reviews:1']})
        candidate=digest('candidate.cpt')
        self.write('check.json',{'candidate_sha256':candidate,'status':'passed','scope':['synthetic signed date fixture']})
        self.write('change.json',{'synthetic':'changed'})
        ledger={'report_id':'synthetic','parent_sha256':'a'*64,'candidate_sha256':candidate,'inventory':ref('inventory.json'),
                'entries':[{'feedback_ref':'source:reviews:1','source':ref('source.json'),'instruction':'Use signed date',
                            'note':'Synthetic fixture only','status':'applied','changes':[ref('change.json')],
                            'verification':[ref('check.json')],'question_ids':[]}]}
        self.write('resolution.json',ledger)
        for number in [2,3]:
            job={**self.job,'iteration':number,'output':'round-'+str(number),'parent_sha256':'a'*64,
                 'feedback_resolution':'resolution.json','feedback_archive':'archive'}
            self.write('job.json',job)
            result=publish(self.root/'job.json')
            self.assertEqual(result['iteration'],number)
            self.assertFalse(result['human_approved'])
            self.assertEqual(result['database'],str(self.database.resolve()))

    def test_optional_native_install_copies_exact_candidate_and_refuses_another_version(self):
        native=self.root/'reportlets';native.mkdir()
        self.write('fr.json',{'username':'synthetic','password':'not-a-real-account'})
        cfg=json.loads((self.root/'config.json').read_text());cfg['native_template']='case-r1/report.cpt'
        self.write('config.json',cfg)
        runtime=json.loads((self.root/'runtime.json').read_text())
        runtime.update(REVIEW_LIVE_CREDENTIALS='fr.json',REVIEW_REPORTLETS_ROOT='reportlets')
        self.write('runtime.json',runtime)
        result=publish(self.root/'job.json')
        target=native/'case-r1/report.cpt'
        self.assertEqual(target.read_bytes(),b'<Synthetic/>')
        self.assertEqual(result['native_candidate']['sha256'],result['candidate_sha256'])
        target.write_bytes(b'Existing different native template')
        self.job['output']='other-release';self.write('job.json',self.job)
        with self.assertRaisesRegex(ValueError,'different'):publish(self.root/'job.json')
        self.assertEqual(target.read_bytes(),b'Existing different native template')


if __name__=='__main__':unittest.main()
