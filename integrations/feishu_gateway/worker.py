"""Run one worker for an MCP database. Bot already starts its own worker."""
import os
from pathlib import Path

from bot import loop
from configuration import bridge_from_environment, directory_from_environment
from process_lock import acquire
from gateway import Gateway


def main(control=None):
    os.umask(0o077)
    path = Path(os.environ["GATEWAY_DB"])
    path.parent.mkdir(parents=True, exist_ok=True)
    gateway = Gateway(path, directory_from_environment())
    bridge = bridge_from_environment()
    worker_lock = acquire(path)
    gateway.recover()
    operation = lambda: gateway.work(bridge)
    if control:
        control.ready()
        operation = control.wrap(operation)
    loop(operation)


if __name__ == "__main__":
    main()
