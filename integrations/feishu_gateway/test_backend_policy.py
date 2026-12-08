import argparse
import json
from pathlib import Path
import tempfile
import unittest
from contextlib import redirect_stdout
import io

from prepare_backend_policy import ROOT, prepare, private_write, probe_matches
from backend_http_bridge import BackendHTTP
from gateway import Actor


class CompanyDeploymentTest(unittest.TestCase):
    def test_only_exact_company_probe_matches(self):
        credentials = ROOT / 'private/company/credentials.json'
        state = ROOT / 'private/company/connection-state.json'
        argv = ['/venv/bin/python', '-B', str(ROOT / 'connect_feishu.py'),
                '--credentials', str(credentials), '--state', str(state)]
        self.assertTrue(probe_matches(argv, ROOT, credentials, state))
        other = argv.copy(); other[4] = str(ROOT / 'private/school/credentials.json')
        self.assertFalse(probe_matches(other, ROOT, credentials, state))
        other = argv.copy(); other[2] = str(ROOT / 'bot.py')
        self.assertFalse(probe_matches(other, ROOT, credentials, state))
        self.assertFalse(probe_matches(['/bin/echo'] + argv[1:], ROOT, credentials, state))

    def test_new_private_binding_rejects_other_people_and_keeps_school_untouched(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            actor = {'tenant': 'company-test', 'app': 'company-app', 'open_id': 'approved-user'}
            private_write(root / 'actor.json', actor)
            private_write(root / 'credentials.json', {'FEISHU_APP_ID': actor['app'],
                                                      'FEISHU_APP_SECRET': 'synthetic-secret'})
            private_write(root / 'school.json', {'unchanged': True})
            args = argparse.Namespace(actor=root / 'actor.json', credentials=root / 'credentials.json',
                                      output=root / 'company-api', backend_root=root / 'backend',
                                      valid_until='2099-01-01T00:00:00+00:00', port=8770)
            output = io.StringIO()
            with redirect_stdout(output):
                prepare(args)
            client_path = args.output / 'backend-api-client.json'
            client = BackendHTTP(client_path)
            self.assertEqual(client.bound_grant(Actor(**actor))['role'], 'admin')
            with self.assertRaises(PermissionError):
                client.bound_grant(Actor(actor['tenant'], actor['app'], 'another-employee'))
            self.assertEqual(json.loads((root / 'school.json').read_text()), {'unchanged': True})
            self.assertEqual(client.config['url'], 'http://127.0.0.1:8770')
            self.assertNotIn(client.config['token'], output.getvalue())
            self.assertEqual(client_path.stat().st_mode & 0o777, 0o600)
            before = client_path.read_bytes()
            with self.assertRaises(RuntimeError):
                prepare(args)
            self.assertEqual(client_path.read_bytes(), before)

    def test_mismatched_application_does_not_prepare(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            private_write(root / 'actor.json', {'app': 'company'})
            private_write(root / 'credentials.json', {'FEISHU_APP_ID': 'school'})
            args = argparse.Namespace(actor=root / 'actor.json', credentials=root / 'credentials.json',
                                      output=root / 'new')
            with self.assertRaises(PermissionError):
                prepare(args)
            self.assertFalse(args.output.exists())


if __name__ == '__main__':
    unittest.main()
