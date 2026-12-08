"""Serve a persistent authenticated HTML report workspace (one bounded worker)."""
import argparse
import signal
import sys
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from report_agent.portal.core import Portal
from report_agent.portal.config_text import load_portal_configuration
from report_agent.portal.server import handler
from report_agent.requirements.workflow import _lock


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config',required=True,type=Path)
    parser.add_argument('--port',type=int,default=18870)
    parser.add_argument('--check-config',action='store_true',help='Validate the private UTF-8 config without starting the service')
    args=parser.parse_args()
    try:
        config=load_portal_configuration(args.config)
    except (ValueError, KeyError) as exc:
        parser.error(str(exc))
    if args.check_config:
        print('HTML workspace configuration passed UTF-8 validation.')
        return
    root=Path(config['root']);root.mkdir(parents=True,exist_ok=True,mode=0o700)
    with _lock(root/'service.lock'):
        portal=Portal(config)
        stopped=threading.Event()
        def work():
            while not stopped.is_set():
                if not portal.process_next():stopped.wait(.7)
        threading.Thread(target=work,name='html-portal-worker',daemon=True).start()
        server=ThreadingHTTPServer(('127.0.0.1',args.port),handler(portal));server.daemon_threads=True
        def stop(*_args):
            stopped.set();threading.Thread(target=server.shutdown,daemon=True).start()
        signal.signal(signal.SIGTERM,stop);signal.signal(signal.SIGINT,stop)
        try:server.serve_forever()
        finally:stopped.set();server.server_close()


if __name__=='__main__':main()
