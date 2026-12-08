"""Offline scenario with the same gateway, worker and card renderer as the bot."""
import json
import tempfile
from pathlib import Path

from bot import card
from bridge import Mock, MockFiles
from gateway import Actor, Directory, Gateway

ACTOR = Actor("mock-tenant", "mock-app", "mock-user")


def identity(actor):
    return dict(tenant_id=actor.tenant, app_id=actor.app, user_id=actor.open_id,
                organization_id="demo-org", department_id="demo-dept")


def setup(path):
    directory = path / "directory.json"
    directory.write_text(json.dumps({
        "people": [identity(ACTOR)], "admins": [],
        "companies": {"demo-org": "DEMO01"},
        "departments": {"demo-org": {"demo-dept": "demo"}},
    }), encoding="utf-8")
    return Gateway(path / "jobs.sqlite", Directory(directory))


class Console:
    def deliver(self, chat, key, payload):
        print(json.dumps(card(payload), ensure_ascii=False))
        return key


def main():
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--files", action="store_true")
    args = parser.parse_args()
    bridge = MockFiles() if args.files else Mock()
    with tempfile.TemporaryDirectory() as folder:
        gateway = setup(Path(folder))
        for index, question in enumerate(("查看九月数据", "那同比呢")):
            key = str(index)
            gateway.submit(ACTOR, "mock-chat", key, key, question, question)
        while gateway.work(bridge):
            while gateway.send(Console()):
                pass


if __name__ == "__main__":
    main()
