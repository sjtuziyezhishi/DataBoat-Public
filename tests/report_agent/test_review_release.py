import json
from pathlib import Path
import runpy
import tarfile
import tempfile
import unittest

from report_agent.review.site import build_review_site
from report_agent.review.release import package_review_release, stage_review_release


class ReviewReleaseTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
        (self.root/'source.cpt').write_bytes(b'<SyntheticReport/>')
        (self.root/'page.png').write_bytes(b'synthetic image')
        config={'title':'Synthetic','candidate_key':'sample','candidate_cpt':'source.cpt','as_of':'2026-01-01',
                'questions':{},'reports':[{'id':'one','title':'One','screenshot':'page.png','question_ids':[]}]}
        (self.root/'config.json').write_text(json.dumps(config))
        build_review_site(self.root/'config.json',self.root/'site')

    def tearDown(self):self.tmp.cleanup()

    def test_release_is_self_contained_and_stages_without_private_config(self):
        archive=self.root/'release.tar.gz'
        package_review_release(self.root/'site',archive)
        receipt=stage_review_release(archive,self.root/'staged')
        self.assertTrue(receipt['verified'])
        runtime=runpy.run_path(str(self.root/'staged/app/server.py'),run_name='synthetic_runtime')
        self.assertTrue(callable(runtime['create_handler']))
        self.assertTrue(callable(runtime['main']))
        self.assertTrue((self.root/'staged/site/sample/candidate.cpt').exists())
        self.assertFalse((self.root/'staged/private').exists())
        with self.assertRaises(ValueError):stage_review_release(archive,self.root/'staged')

    def test_unlisted_review_store_or_modified_asset_is_not_packaged(self):
        (self.root/'site/reviews.sqlite').write_bytes(b'never publish opinions')
        with self.assertRaises(ValueError):package_review_release(self.root/'site',self.root/'bad.tar.gz')
        (self.root/'site/reviews.sqlite').unlink()
        (self.root/'site/sample/index.html').write_text('changed after build')
        with self.assertRaises(ValueError):package_review_release(self.root/'site',self.root/'bad.tar.gz')

    def test_archive_path_traversal_is_rejected(self):
        import io
        archive=self.root/'bad.tar.gz'
        with tarfile.open(archive,'w:gz') as tar:
            entry=tarfile.TarInfo('../outside.txt');entry.size=3;tar.addfile(entry,io.BytesIO(b'bad'))
        with self.assertRaises(ValueError):stage_review_release(archive,self.root/'unsafe')
        self.assertFalse((self.root/'outside.txt').exists())
