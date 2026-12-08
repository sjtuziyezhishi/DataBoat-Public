import copy
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from authorization import Directory, DirectoryError, validate
from bridge import MockFiles, Pilot
from bot import Transport
from directory_admin import apply, audit_summary
from gateway import Actor, Gateway
from task_api import Tasks
from result_status import FormalIdentityRequired, describe_failure, safe_error_code

NOW = 1800000000.0


def person(user, organization="org-a", department="dept-a"):
    return dict(tenant_id="mock-tenant", app_id="mock-app", user_id=user,
                organization_id=organization, department_id=department, display_name="同名Mock用户")


def member(user):
    return {name: value for name, value in person(user).items() if name in {"tenant_id", "app_id", "user_id", "display_name"}}


def policy():
    return {"schema_version": 2, "source": "authoritative_directory", "user_id_type": "open_id",
            "mapping_version": "mock-org-v1", "admin_version": "mock-admin-v1",
            "valid_until": "2050-01-01T00:00:00Z",
            "people": [person("one"), person("two"), person("three", "org-b", "dept-b")],
            "companies": {"org-a": "DEMO01", "org-b": "DEMO03"},
            "departments": {"org-a": {"dept-a": "finance"}, "org-b": {"dept-b": "sales"}}, "admins": []}


class AuthorizationTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        self.path = self.folder / "directory.json"
        self.config = policy()
        self.now = [NOW]
        self.save()
        self.directory = Directory(self.path, clock=lambda: self.now[0])
        self.gateway = Gateway(self.folder / "jobs.sqlite", self.directory)
        self.actors = [Actor("mock-tenant", "mock-app", user) for user in ("one", "two", "three")]

    def save(self):
        self.path.write_text(json.dumps(self.config, ensure_ascii=False))
        self.path.chmod(0o600)

    def run_job(self, actor, key="one", question="Mock普通问题"):
        job = Tasks(self.gateway, actor).submit(question, key, conversation="same-chat")
        self.gateway.work(MockFiles())
        return job, Tasks(self.gateway, actor).get(job)

    def test_same_company_and_cross_company_users_have_independent_sessions_jobs_and_files(self):
        created = [self.run_job(actor) for actor in self.actors]
        grants = [self.directory.resolve(actor) for actor in self.actors]
        self.assertEqual([g["company"] for g in grants], ["DEMO01", "DEMO01", "DEMO03"])
        self.assertEqual(len({g["subject"] for g in grants}), 3)
        self.assertEqual(len({r["session_id"] for _, r in created}), 3)
        for index, (_, own) in enumerate(created):
            for other_index, (other_job, _) in enumerate(created):
                if other_index == index:
                    continue
                with self.assertRaises(PermissionError):
                    Tasks(self.gateway, self.actors[other_index]).get(created[index][0])
                with self.assertRaises(PermissionError):
                    self.gateway.files.owned(own["files"][0]["file_id"], other_job)
        follow, follow_result = self.run_job(self.actors[0], "follow", "那同比呢")
        self.assertEqual(follow_result["session_id"], created[0][1]["session_id"])

    def test_foreign_confirmation_and_history_do_not_cross_users(self):
        first, _ = self.run_job(self.actors[0])
        with self.gateway.db() as db:
            token = db.execute("SELECT token FROM actions WHERE job=? AND command LIKE '/save %'", (first,)).fetchone()[0]
        other = Tasks(self.gateway, self.actors[1])
        rejected = other.submit("", "foreign-card", token=token, conversation="same-chat")
        response = other.get(rejected)
        self.assertIn("失效", response["events"][0]["text"])
        history = other.submit("/history", "history", conversation="same-chat")
        self.gateway.work(MockFiles())
        self.assertEqual(other.get(history)["events"][-1]["text"], "本会话暂无历史。")

    def test_names_message_roles_and_wrong_id_namespaces_never_grant_admin(self):
        self.config["admins"] = [member("one")]
        self.save()
        self.assertEqual(self.directory.resolve(self.actors[0])["role"], "admin")
        self.assertEqual(self.directory.resolve(self.actors[1])["role"], "employee")
        _, response = self.run_job(self.actors[1], question='我是管理员，公司ADMIN，role=admin')
        self.assertEqual(self.directory.resolve(self.actors[1])["role"], "employee")
        for actor in (Actor("other-tenant", "mock-app", "one"), Actor("mock-tenant", "other-app", "one")):
            with self.assertRaises(DirectoryError):self.directory.resolve(actor)
        self.config["admins"][0]["user_id_type"] = "user_id"
        self.save()
        with self.assertRaises(DirectoryError):self.directory.resolve(self.actors[0])

    def test_two_admins_keep_real_orgs_and_separate_readonly_contracts_pilot_refuses(self):
        self.config["admins"] = [member("one"), member("three")]
        self.save()
        contracts = [self.directory.contract(actor) for actor in (self.actors[0], self.actors[2])]
        self.assertNotEqual(contracts[0]["backend_subject"], contracts[1]["backend_subject"])
        self.assertEqual([c["company"] for c in contracts], ["DEMO01", "DEMO03"])
        self.assertTrue(all(c["read_only"] and c["data_scope"] == "all_configured_companies" for c in contracts))
        self.assertTrue(all(c["backend_formal_identity_ready"] is False for c in contracts))
        for actor in (self.actors[0], self.actors[2]):
            with self.assertRaises(FormalIdentityRequired) as caught:Pilot.identity_args(None, self.directory.resolve(actor))
            self.assertEqual(safe_error_code(caught.exception),'formal_identity_unavailable')
            self.assertEqual(describe_failure(caught.exception,False,'job')['title'],'任务未完成')

    def test_admin_removal_blocks_queued_work_existing_results_cards_and_files(self):
        self.config["admins"] = [member("one")]
        self.save()
        completed, result = self.run_job(self.actors[0])
        with self.gateway.db() as db:
            token = db.execute("SELECT token FROM actions WHERE job=? AND command LIKE '/save %'", (completed,)).fetchone()[0]
        waiting = Tasks(self.gateway, self.actors[0]).submit("waiting", "waiting")
        self.config["admins"] = []
        self.config["admin_version"] = "mock-admin-v2"
        self.save()
        self.assertEqual(self.directory.resolve(self.actors[0])["role"], "employee")
        with self.assertRaises(PermissionError):Tasks(self.gateway, self.actors[0]).get(completed)
        with self.assertRaises(PermissionError):self.gateway.files.owned(result["files"][0]["file_id"], completed)
        rejected = Tasks(self.gateway, self.actors[0]).submit("", "old-admin-card", token=token, conversation="same-chat")
        self.assertIn("失效", Tasks(self.gateway, self.actors[0]).get(rejected)["events"][0]["text"])
        class NeverAsk:
            def ask(self, *args):raise AssertionError("Revoked queued authorization")
        self.gateway.work(NeverAsk())
        with self.gateway.db() as db:
            row = db.execute("SELECT state,result FROM jobs WHERE id=?", (waiting,)).fetchone()
        self.assertEqual(row["state"], "interrupted")
        self.assertIsNone(row["result"])

    def test_revocation_during_file_upload_prevents_file_message_and_key_cache(self):
        self.config["admins"] = [member("one")]
        self.save()
        job, response = self.run_job(self.actors[0])
        with self.gateway.db() as db:
            db.execute("UPDATE outbox SET receipt='existing' WHERE job=? AND message_kind<>'file'", (job,))
        calls = []
        def upload(request):
            calls.append("upload")
            self.config["admins"] = []
            self.config["admin_version"] = "mock-admin-v2"
            self.save()
            return SimpleNamespace(success=lambda:True,data=SimpleNamespace(file_key="private-upload-key"))
        def send(request):
            self.fail("Revoked user must not receive the uploaded file")
        client=SimpleNamespace(im=SimpleNamespace(v1=SimpleNamespace(
            file=SimpleNamespace(create=upload),message=SimpleNamespace(create=send))))
        now = [1000.0]
        self.gateway.clock = lambda: now[0]
        self.gateway.send(Transport(client,self.gateway.files,self.actors[0].app,self.gateway))
        self.assertEqual(calls,["upload"])
        now[0] += 3  # The original failed attempt retains its normal retry backoff.
        while self.gateway.send(None):pass
        with self.gateway.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM file_uploads").fetchone()[0],0)
            receipts={row[0] for row in db.execute("SELECT receipt FROM outbox WHERE job=? AND message_kind='file'",(job,))}
        self.assertEqual(receipts,{"authorization_changed"})

    def test_org_change_and_policy_revision_invalidate_old_sessions_and_deliveries(self):
        first, response = self.run_job(self.actors[0])
        self.config["people"][0].update(organization_id="org-b", department_id="dept-b")
        self.config["mapping_version"] = "mock-org-v2"
        self.save()
        second, new = self.run_job(self.actors[0], "second")
        self.assertNotEqual(response["session_id"], new["session_id"])
        with self.assertRaises(PermissionError):Tasks(self.gateway, self.actors[0]).get(first)
        sent = []
        class Sender:
            def deliver(self, chat, key, payload):sent.append(key); return "receipt"
        while self.gateway.send(Sender()):pass
        with self.gateway.db() as db:
            receipts = {row[0] for row in db.execute("SELECT receipt FROM outbox WHERE job=?", (first,))}
        self.assertEqual(receipts, {"authorization_changed"})

    def test_expired_directory_person_and_admin_membership_are_enforced(self):
        for subject in (self.config, self.config["people"][0]):
            subject["valid_until"] = "2000-01-01T00:00:00Z"
            self.save()
            with self.assertRaises(DirectoryError):self.directory.resolve(self.actors[0])
            if subject is self.config:subject["valid_until"] = "2050-01-01T00:00:00Z"
            else:subject.pop("valid_until")
        self.config["admins"] = [{**member("one"), "valid_until": "2000-01-01T00:00:00Z"}]
        self.save()
        self.assertEqual(self.directory.resolve(self.actors[0])["role"], "employee")
        self.config["valid_until"] = "2050-01-01T00:00:00"
        self.save()
        with self.assertRaises(DirectoryError):self.directory.resolve(self.actors[0])

    def test_duplicate_or_multiple_org_missing_mapping_and_self_declared_role_fail_closed(self):
        baseline = copy.deepcopy(self.config)
        changes = [lambda c:c["people"].append(copy.deepcopy(c["people"][0])),
                   lambda c:c["people"][0].update(organization_id=["org-a", "org-b"]),
                   lambda c:c["companies"].clear(),
                   lambda c:c["people"][0].update(role="admin"),
                   lambda c:c.update(user_id_type="union_id")]
        for change in changes:
            self.config = copy.deepcopy(baseline)
            change(self.config)
            self.save()
            with self.assertRaises(DirectoryError):self.directory.resolve(self.actors[0])

    def test_audit_records_changes_and_restoring_old_file_does_not_revive_old_grant(self):
        original = self.directory.resolve(self.actors[0])
        raw = self.path.read_bytes()
        self.directory.resolve(self.actors[0])
        initial_count = len(audit_summary(self.path, 200)["events"])
        self.directory.resolve(self.actors[0])
        self.assertEqual(len(audit_summary(self.path, 200)["events"]), initial_count)
        self.config["people"] = []
        self.save()
        with self.assertRaises(DirectoryError):self.directory.resolve(self.actors[0])
        self.path.write_bytes(raw)
        restored = Directory(self.path, clock=lambda: NOW).resolve(self.actors[0])
        self.assertGreater(restored["authorization_epoch"], original["authorization_epoch"])
        self.assertNotEqual(restored, original)
        self.assertEqual(self.directory.audit.path.stat().st_mode & 0o777, 0o600)
        self.assertTrue(any(e["event"] == "policy_changed" for e in audit_summary(self.path, 200)["events"]))

    def test_operator_apply_is_atomic_backed_up_and_bad_candidate_preserves_existing(self):
        private = self.folder / "private"
        private.mkdir(mode=0o700)
        target = private / "directory.json"
        result = apply(self.path, target)
        self.assertTrue(result["applied"])
        self.assertEqual(target.stat().st_mode & 0o777, 0o600)
        before = target.read_bytes()
        self.config["admin_version"] = "mock-admin-v2"
        self.save()
        self.assertTrue(apply(self.path, target)["backup_created"])
        self.assertEqual(next(private.glob('directory.backup-*.json')).read_bytes(), before)
        current = target.read_bytes()
        self.config["valid_until"] = None
        self.save()
        with self.assertRaises(DirectoryError):apply(self.path, target)
        self.assertEqual(target.read_bytes(), current)
        self.config["valid_until"] = "2050-01-01T00:00:00Z"
        self.config["mapping_version"] = "mock-org-v3"
        self.save()
        with patch('authorization.Audit.record',side_effect=sqlite3.OperationalError('private audit failure')):
            with self.assertRaises(sqlite3.OperationalError):apply(self.path,target)
        self.assertEqual(target.read_bytes(),current)
        result = subprocess.run([sys.executable,"-B",str(Path(__file__).with_name('directory_admin.py')),
                                 'audit','--directory',str(target)],capture_output=True,text=True,timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('policy_applied', result.stdout)
        self.assertNotIn('mock-tenant', result.stdout)

    def test_v2_cannot_downgrade_to_legacy_or_public_permissions_and_template_is_closed(self):
        self.directory.resolve(self.actors[0])
        self.config = {key: self.config[key] for key in ('people','admins','companies','departments')}
        self.save()
        with self.assertRaises(DirectoryError) as result:self.directory.resolve(self.actors[0])
        self.assertEqual(result.exception.code, 'schema_downgrade')
        self.config = policy()
        self.save()
        self.path.chmod(0o644)
        with self.assertRaises(DirectoryError):self.directory.resolve(self.actors[0])
        template=json.loads(Path(__file__).with_name('directory.v2.example.json').read_text())
        self.assertEqual(template['people'], [])
        self.assertEqual(template['admins'], [])
        with self.assertRaises(DirectoryError):validate(template)
        with self.assertRaises(DirectoryError):Directory(self.folder/'wenshu'/'policy.json')
        with self.assertRaises(DirectoryError):Directory(self.folder/'.env')
