"""Private detached service control. No public listener, PID-based killing or ask retries."""
import argparse
import fcntl
import hashlib
import hmac
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import secrets
import signal
import socket
import sqlite3
import subprocess
import sys
import threading
import time

from configuration import load_config

ROOT = Path(__file__).resolve().parent


def private_directory(path):
    path = Path(path)
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.is_symlink() or path.stat().st_uid != os.getuid():
        raise PermissionError("Unsafe service directory")
    path.chmod(0o700)
    return path


def read_state(folder):
    path = folder / "state.json"
    if path.is_symlink():
        raise PermissionError()
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return {}


def lease_busy(folder):
    with (folder / "runtime.lock").open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
    return False


def request(folder, command):
    state = read_state(folder)
    if not state:
        return None
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(2)
            client.connect(str(folder / "s"))
            client.sendall((json.dumps({"token": state["token"], "command": command}) + "\n").encode())
            with client.makefile("rb") as stream:
                raw = stream.readline(16384)
        return json.loads(raw) if raw else None
    except (OSError, ValueError, KeyError):
        return None


def status(folder):
    result = request(folder, "status")
    if result is not None:
        return result
    state = read_state(folder)
    return {"status": "unresponsive" if lease_busy(folder) else "stopped",
            "last_phase": state.get("phase"), "error_type": state.get("error_type"),
            "connection_verified": False}


class Runtime:
    def __init__(self, folder, service):
        self.folder, self.service = folder, service
        self.condition = threading.Condition(threading.RLock())
        self.active = 0
        self.draining = False
        self.exit_ready = False
        self.closed = False
        self.phase = "starting"
        self.token = secrets.token_hex(32)
        self.error_type = None
        self.database = None
        log_path = folder / "events.jsonl"
        if log_path.is_symlink():
            raise PermissionError()
        self.logger = logging.Logger("feishu_service", logging.INFO)
        self.handler = RotatingFileHandler(log_path, maxBytes=1000000, backupCount=3, encoding="utf-8")
        log_path.chmod(0o600)
        self.logger.addHandler(self.handler)
        self.write_state()

    def event(self, name, **fields):
        # Call sites supply only literal names, counters and exception type names.
        allowed = {k: v for k, v in fields.items() if k in {"error_type", "active_operations", "service"}}
        self.logger.info(json.dumps({"time_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                                     "event": name, **allowed}, ensure_ascii=False))

    def write_state(self):
        data = {"pid": os.getpid(), "token": self.token, "phase": self.phase,
                "service": self.service, "error_type": self.error_type}
        path = self.folder / ("state-" + secrets.token_hex(6) + ".tmp")
        with path.open("x") as stream:
            path.chmod(0o600)
            json.dump(data, stream)
        path.replace(self.folder / "state.json")

    def snapshot(self):
        with self.condition:
            result = {"status": self.phase, "pid": os.getpid(), "service": self.service,
                      "active_operations": self.active, "connection_verified": False}
        if self.database and self.database.is_file():
            try:
                with sqlite3.connect(self.database.as_uri() + "?mode=ro", uri=True, timeout=1) as db:
                    result["jobs"] = dict(db.execute("SELECT state,count(*) FROM jobs GROUP BY state"))
                    result["delivery_pending"] = db.execute(
                        "SELECT count(*) FROM outbox WHERE receipt IS NULL").fetchone()[0]
                    result["delivery_exhausted"] = db.execute(
                        "SELECT count(*) FROM outbox WHERE receipt IS NULL AND attempts>=5").fetchone()[0]
            except sqlite3.Error:
                result["task_store_readable"] = False
        return result

    def ready(self):
        self.database = Path(os.environ["GATEWAY_DB"]).resolve()
        with self.condition:
            self.phase = "draining" if self.draining else "running"
            self.write_state()
        self.event("runtime_ready", service=self.service)

    def wrap(self, operation):
        def wrapped():
            with self.condition:
                if self.draining:
                    return False
                self.active += 1
            try:
                return operation()
            except Exception as error:
                self.event("operation_error", error_type=type(error).__name__)
                raise
            finally:
                with self.condition:
                    self.active -= 1
                    self.condition.notify_all()
        return wrapped

    def stop(self):
        with self.condition:
            if self.draining:
                return
            self.draining, self.phase = True, "draining"
            self.write_state()
            self.event("stop_requested", active_operations=self.active)
        threading.Thread(target=self.finish_stop, daemon=True).start()

    def finish_stop(self):
        with self.condition:
            while self.active:
                self.condition.wait(timeout=1)
            self.exit_ready = True
        os.kill(os.getpid(), signal.SIGTERM)  # Only ever signals this runtime itself.

    def on_signal(self, number, frame):
        if self.exit_ready:
            raise SystemExit(0)
        self.stop()

    def listen(self, server):
        while not self.closed:
            try:
                client, _ = server.accept()
                with client:
                    client.settimeout(2)
                    with client.makefile("rb") as stream:
                        data = json.loads(stream.readline(2048))
                    token = data.get("token")
                    if not isinstance(token, str) or not hmac.compare_digest(token, self.token):
                        result = {"status": "unauthorized"}
                    elif data.get("command") == "stop":
                        self.stop()
                        result = self.snapshot()
                    elif data.get("command") == "status":
                        result = self.snapshot()
                    else:
                        result = {"status": "unknown_command"}
                    client.sendall((json.dumps(result) + "\n").encode())
            except (OSError, ValueError, AttributeError):
                continue


def serve(args, folder):
    with (folder / "runtime.lock").open("a") as lease:
        fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
        runtime = Runtime(folder, args.service)
        signal.signal(signal.SIGHUP, signal.SIG_IGN)
        signal.signal(signal.SIGTERM, runtime.on_signal)
        signal.signal(signal.SIGINT, runtime.on_signal)
        address = folder / "s"
        bound = False
        try:
            if address.is_symlink():
                raise PermissionError()
            address.unlink(missing_ok=True)
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
                server.bind(str(address))
                bound = True
                server.listen(4)
                threading.Thread(target=runtime.listen, args=(server,), daemon=True).start()
                os.environ.update(load_config(args.config, args.credentials))
                runtime.event("process_started", service=args.service)
                if args.service == "worker":
                    from worker import main
                else:
                    from bot import main
                main(control=runtime)
                runtime.phase = "stopped"
        except SystemExit:
            runtime.phase = "stopped"
        except Exception as error:
            runtime.phase, runtime.error_type = "failed", type(error).__name__
            runtime.event("process_failed", error_type=runtime.error_type)
        finally:
            # A fatal receiver error must not abandon an in-flight backend call.
            with runtime.condition:
                runtime.draining = True
                while runtime.active:
                    runtime.condition.wait(timeout=1)
            runtime.closed = True
            runtime.write_state()
            runtime.event("process_exited")
            runtime.handler.close()
            if bound:
                address.unlink(missing_ok=True)


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("start", "stop", "status", "logs", "_serve"))
    parser.add_argument("--config", required=True)
    parser.add_argument("--credentials")
    parser.add_argument("--service", choices=("bot", "worker"), default="bot")
    parser.add_argument("--state-dir")
    parser.add_argument("--wait", type=float, default=10)
    parser.add_argument("--lines", type=int, default=20)
    args = parser.parse_args()
    args.config = str(Path(args.config).resolve())
    if args.credentials:
        args.credentials = str(Path(args.credentials).resolve())
    identity = hashlib.sha256((args.config + ":" + args.service).encode()).hexdigest()[:12]
    try:
        folder = private_directory(args.state_dir or ROOT / "private" / "svc" / identity).resolve()
        if len(os.fsencode(folder / "s")) > 100:
            raise ValueError("Use a shorter private state directory")
        if args.action == "_serve":
            serve(args, folder)
            return 0
        if args.action == "status":
            print(json.dumps(status(folder)))
            return 0
        if args.action == "logs":
            path = folder / "events.jsonl"
            if path.is_symlink():
                raise PermissionError()
            lines = path.read_text().splitlines() if path.is_file() else []
            for line in lines[-max(1, min(args.lines, 200)):]:
                print(line)
            return 0
        with (folder / "manager.lock").open("a") as manager:
            fcntl.flock(manager, fcntl.LOCK_EX)
            if args.action == "stop":
                request(folder, "stop")
                until = time.monotonic() + max(0, min(args.wait, 30))
                while lease_busy(folder) and time.monotonic() < until:
                    time.sleep(0.1)
                result = status(folder)
                print(json.dumps(result))
                return 0 if result["status"] in {"stopped", "draining"} else 1
            current = status(folder)
            if current["status"] != "stopped":
                print(json.dumps({"start": "already_running_or_unresponsive", **current}))
                return 0 if current["status"] == "running" else 1
            command = [sys.executable, "-B", str(ROOT / "run.py"), "--config", args.config,
                       "--service", args.service, "--check"]
            if args.credentials:
                command += ["--credentials", args.credentials]
            check = subprocess.run(command, capture_output=True, text=True, timeout=15)
            if check.returncode:
                print(json.dumps({"start": "preflight_failed", "report": json.loads(check.stdout)}))
                return 1
            command = [sys.executable, "-B", str(Path(__file__).resolve()), "_serve",
                       "--config", args.config, "--service", args.service, "--state-dir", str(folder)]
            if args.credentials:
                command += ["--credentials", args.credentials]
            child = subprocess.Popen(command, cwd=ROOT, stdin=subprocess.DEVNULL,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                     close_fds=True, start_new_session=True)
            until = time.monotonic() + max(1, min(args.wait, 30))
            while time.monotonic() < until:
                current = status(folder)
                if current["status"] == "running":
                    # Give immediate startup failures a chance to be recorded.
                    time.sleep(0.2)
                    current = status(folder)
                    if current["status"] == "running":
                        print(json.dumps({"start": "started", **current}))
                        return 0
                if child.poll() is not None:
                    break
                time.sleep(0.1)
            print(json.dumps({"start": "not_ready", **status(folder)}))
            return 1
    except Exception as error:
        print(json.dumps({"service_error_type": type(error).__name__}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
