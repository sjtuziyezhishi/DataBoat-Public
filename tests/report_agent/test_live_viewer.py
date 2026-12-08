import unittest
from report_agent.review.live_viewer import allowed_viewer_request

class LiveViewerPolicyTests(unittest.TestCase):
 def test_native_report_and_resources(self):
  self.assertTrue(allowed_viewer_request('GET','/webroot/decision/view/report?viewlet=demo%2Forders.cpt&op=view'))
  self.assertTrue(allowed_viewer_request('POST','/webroot/decision/view/report'))
  self.assertTrue(allowed_viewer_request('GET','/webroot/decision/resources?path=report.js'))
 def test_rejects_management_and_other_templates(self):
  for method,path in [('GET','/webroot/decision/user'),('POST','/webroot/decision/login'),('GET','/webroot/decision/report/memory/control/config'),('DELETE','/webroot/decision/view/report'),('GET','/webroot/decision/view/report?viewlet=other.cpt'),('GET','/webroot/decision/view/report?viewlet=a.cpt&viewlet=demo%2Forders.cpt')]:
   self.assertFalse(allowed_viewer_request(method,path),(method,path))
 def test_companion_allowed(self):
  self.assertTrue(allowed_viewer_request('GET','/webroot/decision/view/report?viewlet=%2Fdemo%2Fdetail.cpt',
                                         allowed_templates={'demo/detail.cpt'}))
  self.assertFalse(allowed_viewer_request('GET','/webroot/decision/view/report?viewlet=demo/detail.cpt'))

class LiveViewerHeaderTests(unittest.TestCase):
 def test_native_response_budget_rejects_overflow_but_allows_exact_boundary(self):
  from unittest.mock import MagicMock,patch
  from report_agent.review.live_viewer import with_live_viewer
  class Base:
   def session(self):return 'synthetic-session'
  handler=with_live_viewer(Base,'unused-private-path',template='review/current.cpt',companion_templates=[])
  for content,status in [(b'12345678',200),(b'123456789',502)]:
   with self.subTest(length=len(content)):
    instance=handler();instance.path='/webroot/decision/view/report';instance.command='GET';instance.headers={};instance.reply=MagicMock()
    connection=MagicMock();response=connection.getresponse.return_value;response.read.return_value=content;response.status=200;response.getheaders.return_value=[];response.getheader.side_effect=lambda key,default='':default
    with patch('http.client.HTTPConnection',return_value=connection),patch('report_agent.review.live_viewer.MAX_NATIVE_RESPONSE_BYTES',8):instance.live_request()
    response.read.assert_called_once_with(9)
    self.assertEqual(instance.reply.call_args.args[0],status)

 def test_empty_native_post_does_not_use_review_answer_body_reader(self):
  from unittest.mock import MagicMock,patch
  from report_agent.review.live_viewer import with_live_viewer
  class Base:
   def session(self):return 'synthetic-session'
   def body(self):raise ValueError('Empty review answers are forbidden')
  handler=with_live_viewer(Base,'unused-private-path',template='review/current.cpt',companion_templates=[])
  instance=handler();instance.path='/webroot/decision/view/report?op=synthetic';instance.command='POST';instance.headers={'Content-Length':'0'};instance.reply=MagicMock()
  connection=MagicMock();response=connection.getresponse.return_value;response.read.return_value=b'{}';response.status=200;response.getheaders.return_value=[];response.getheader.side_effect=lambda key,default='':default
  with patch('http.client.HTTPConnection',return_value=connection):instance.live_request()
  connection.request.assert_called_once()
  self.assertEqual(instance.reply.call_args.args[0],200)

 def test_preserves_report_session_headers(self):
  from report_agent.review.live_viewer import upstream_headers
  h=upstream_headers({'sessionID':'sample','X-FR-Session-ID':'sample2','Origin':'https://example.test','Host':'example.test','Connection':'keep-alive','Content-Length':'100'})
  self.assertEqual(h['sessionID'],'sample');self.assertEqual(h['X-FR-Session-ID'],'sample2');self.assertEqual(h['Origin'],'https://example.test');self.assertNotIn('Connection',h);self.assertNotIn('Content-Length',h)

class LiveViewerResponseHeaderTests(unittest.TestCase):
 def test_preserves_native_response_session(self):
  from report_agent.review.live_viewer import downstream_headers
  h=downstream_headers([('sessionID','example'),('Content-Type','application/json'),('Content-Encoding','gzip'),('Content-Length','12')])
  self.assertEqual(h['sessionID'],'example');self.assertNotIn('Content-Encoding',h);self.assertNotIn('Content-Length',h)

 def test_configured_template_and_initial_parameters_are_used(self):
  import tempfile,json
  from pathlib import Path
  from unittest.mock import MagicMock,patch
  from urllib.parse import urlsplit,parse_qs
  from report_agent.review.live_viewer import with_live_viewer
  class Base:
   def session(self):return 'synthetic-session'
  with tempfile.TemporaryDirectory() as temporary:
   credentials=Path(temporary)/'private.json';credentials.write_text('{}')
   handler=with_live_viewer(Base,credentials,template='review/current.cpt',companion_templates=[],initial_parameters={'dates':'2026-10-21'})
   instance=handler();instance.path='/live-report';instance.command='GET';instance.reply=MagicMock()
   connection=MagicMock();connection.getresponse.return_value.read.return_value=json.dumps({'data':{'accessToken':'synthetic-token'}}).encode()
   with patch('http.client.HTTPConnection',return_value=connection):self.assertTrue(instance.live_request())
   location=instance.reply.call_args.kwargs['headers']['Location'];query=parse_qs(urlsplit(location).query)
   self.assertEqual(query['viewlet'],['review/current.cpt']);self.assertEqual(query['dates'],['2026-10-21'])
