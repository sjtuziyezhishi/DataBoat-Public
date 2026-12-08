from contextlib import closing,nullcontext
import hashlib
import json
from pathlib import Path
import socket
import sqlite3
import os
import signal
import sys
import time
import tempfile
import threading
import unittest
from unittest.mock import patch
from http.server import ThreadingHTTPServer

from report_agent.review.publisher import publish
from report_agent.review.portal import ReviewPortalConfig,create_handler
from report_agent.review.service import start,status,probe,_matches,_command


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name)
        (self.root/'candidate.cpt').write_bytes(b'<Synthetic/>')
        self.write('config.json',{'report_id':'synthetic','title':'Synthetic','candidate_key':'case-r1',
            'candidate_cpt':'candidate.cpt','as_of':'2026-01-01','questions':{},
            'reports':[{'id':'one','title':'One','preview_status':'pending','question_ids':[]}]})
        self.runtime={'REVIEW_DB':str(self.root/'opinions.sqlite3'),'REVIEW_USER':'qa',
                      'REVIEW_PASSWORD':'private-qa','REVIEW_SECRET':'private-secret'}
        self.write('runtime.json',self.runtime)
        self.write('job.json',{'config':'config.json','runtime_config':'runtime.json','output':'release','iteration':1,'port':18762})
        self.deployment=publish(self.root/'job.json');self.path=self.root/'release/deployment.json'

    def write(self,name,value):(self.root/name).write_text(json.dumps(value),encoding='utf8')
    def tearDown(self):self.temp.cleanup()

    def test_background_start_is_explicitly_linux_only(self):
        with patch('report_agent.review.service.sys.platform','win32'):
            with self.assertRaisesRegex(ValueError,'Linux'):start(self.path)

    def test_occupied_port_does_not_launch_or_stop_other_services(self):
        with closing(socket.socket()) as busy:
            busy.bind(('127.0.0.1',0));busy.listen()
            self.deployment['port']=busy.getsockname()[1];self.write('release/deployment.json',self.deployment)
            with patch('report_agent.review.service.sys.platform','linux'),patch('report_agent.review.service._deployment_lock',return_value=nullcontext()),patch('report_agent.review.service.subprocess.Popen') as process:
                with self.assertRaises(OSError):start(self.path)
                process.assert_not_called()
            self.assertEqual(busy.getsockname()[1],self.deployment['port'])

    def test_missing_process_cannot_be_reported_ready(self):
        result=status(self.path)
        self.assertFalse(result['ready'])
        self.assertFalse(result['process_matches'])

    def test_modified_release_is_rejected_before_start(self):
        Path(self.deployment['server']).write_text('print("changed")')
        with patch('report_agent.review.service.sys.platform','linux'):
            with self.assertRaisesRegex(ValueError,'fingerprint'):start(self.path)

    def test_probe_requires_authenticated_candidate_bytes_not_just_health(self):
        self.runtime['REVIEW_ROOT']=self.deployment['site']
        config=ReviewPortalConfig.from_env(self.runtime)
        server=ThreadingHTTPServer(('127.0.0.1',0),create_handler(config))
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        try:
            result=probe(self.deployment,self.runtime,port=server.server_port)
            self.assertTrue(result['authenticated_candidate_verified'])
            wrong={**self.deployment,'candidate_sha256':'0'*64}
            with self.assertRaisesRegex(ValueError,'fingerprint'):probe(wrong,self.runtime,port=server.server_port)
        finally:server.shutdown();server.server_close();thread.join()

    @unittest.skipUnless(sys.platform.startswith('linux'),'Real background restart requires Linux /proc')
    def test_linux_restart_after_authenticated_request_reuses_port_without_losing_database(self):
        with closing(socket.socket()) as listener:
            listener.bind(('127.0.0.1',0));self.deployment['port']=listener.getsockname()[1]
        self.write('release/deployment.json',self.deployment)
        owned=[]
        try:
            first=start(self.path);owned.append(first['pid'])
            repeated=start(self.path)
            self.assertEqual(first['pid'],repeated['pid'])
            self.assertTrue(repeated['reused_existing_process'])
            os.kill(first['pid'],signal.SIGTERM)
            for _ in range(100):
                if not status(self.path)['process_matches']:break
                time.sleep(.05)
            second=start(self.path);owned.append(second['pid'])
            self.assertTrue(second['ready'])
            self.assertNotEqual(first['pid'],second['pid'])
            with closing(sqlite3.connect(self.root/'opinions.sqlite3')) as database:
                self.assertEqual(database.execute('PRAGMA quick_check').fetchone()[0],'ok')
        finally:
            for pid in owned:
                try:
                    expected=_command(self.deployment)
                    if _matches({'pid':pid,'command':expected},expected):os.kill(pid,signal.SIGTERM)
                except ProcessLookupError:pass


if __name__=='__main__':unittest.main()
