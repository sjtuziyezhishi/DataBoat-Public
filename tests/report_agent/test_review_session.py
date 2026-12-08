"""An expired browser session must not turn a JSON endpoint into HTML."""
import hashlib
import hmac
import json
import time
import urllib.error
import urllib.request
from unittest.mock import patch
from .test_review_portal import ReviewPortalTests
from report_agent.review.portal import ReviewPortalConfig


class ReviewSessionTests(ReviewPortalTests):
    def test_login_persists_for_30_days_including_browser_reopen(self):
        jar = next(handler.cookiejar for handler in self.client.handlers if hasattr(handler, 'cookiejar'))
        cookie = next(cookie for cookie in jar if cookie.name == 'm1_review')
        started = time.time()
        self.assertFalse(cookie.discard, 'Login must persist when the browser is closed')
        self.assertAlmostEqual(cookie.expires - started, 30 * 86400, delta=5)
        for age in (2 * 3600, 29 * 86400):
            with patch('report_agent.review.portal.time.time', return_value=started + age):
                response = self.client.open(self.base + '/csrf')
                self.assertEqual(response.status, 200)
                self.assertTrue(json.load(response)['csrf'])

    def test_session_duration_is_configurable_without_changing_credentials(self):
        env = {'REVIEW_ROOT': str(self.root), 'REVIEW_DB': str(self.config.database),
               'REVIEW_USER': self.config.user, 'REVIEW_PASSWORD': self.config.password,
               'REVIEW_SECRET': self.config.secret, 'REVIEW_SESSION_SECONDS': '7200'}
        self.assertEqual(ReviewPortalConfig.from_env(env).session_seconds, 7200)
        env['REVIEW_SESSION_SECONDS'] = '0'
        with self.assertRaises(ValueError):
            ReviewPortalConfig.from_env(env)

    def test_expired_json_get_returns_401_without_login_redirect(self):
        expiry=str(int(time.time())-1)
        raw=expiry+'.synthetic-expired'
        signature=hmac.new(self.config.secret.encode(),raw.encode(),hashlib.sha256).hexdigest()
        cookie='m1_review='+raw+'.'+signature
        for endpoint in ('/csrf','/stage-reviews?audience=finance&cpt_sha256='+self.sha):
            request=urllib.request.Request(self.base+endpoint,headers={'Cookie':cookie})
            try:
                response=self.client.open(request)
                status=response.status;body=response.read();content_type=response.headers.get('Content-Type','')
            except urllib.error.HTTPError as error:
                status=error.code;body=error.read();content_type=error.headers.get('Content-Type','')
            self.assertEqual(status,401)
            self.assertIn('application/json',content_type)
            self.assertEqual(json.loads(body)['code'],'session_expired')

    def test_static_page_still_redirects_to_login(self):
        response=urllib.request.urlopen(urllib.request.Request(self.base+'/',headers={'Cookie':'m1_review=invalid'}))
        self.assertEqual(response.status,200)
        self.assertTrue(response.url.endswith('/login'))
        self.assertIn(b'<meta',response.read())
