import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from report_agent.review.runtime import main


class RuntimePreviewIdentityTests(unittest.TestCase):
    def test_stale_live_template_is_rejected_before_opening_store(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);site=root/'site';site.mkdir()
            (site/'build-manifest.json').write_text(json.dumps({'native_template':'review/current.cpt'}))
            credentials=root/'fr.json';credentials.write_text('{}')
            config=root/'config.json';config.write_text(json.dumps({'REVIEW_ROOT':str(site),'REVIEW_DB':str(root/'private/reviews.sqlite'),
                'REVIEW_USER':'fixture','REVIEW_PASSWORD':'synthetic','REVIEW_SECRET':'synthetic',
                'REVIEW_LIVE_CREDENTIALS':str(credentials),'REVIEW_LIVE_TEMPLATE':'review/old.cpt'}))
            with patch.dict('os.environ',{},clear=True), patch('report_agent.review.runtime.create_handler') as create, patch('report_agent.review.runtime.ThreadingHTTPServer'):
                with self.assertRaises(SystemExit):main(['--config',str(config)])
                create.assert_not_called()
