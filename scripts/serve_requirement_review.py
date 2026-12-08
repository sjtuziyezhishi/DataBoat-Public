"""Serve one explicitly bound candidate review on loopback by default."""
import argparse
import json
import os
import sys
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from report_agent.requirements.review_site import create_requirement_handler


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--candidate', required=True)
    parser.add_argument('--confirmation-db', required=True)
    parser.add_argument('--bundle', help='Explicit immutable report bundle directory')
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--port', type=int, default=8768)
    args = parser.parse_args()
    accounts_path = os.environ.get('REQUIREMENT_REVIEW_ACCOUNTS_FILE')
    accounts = json.loads(Path(accounts_path).read_text(encoding='utf-8-sig')) if accounts_path else None
    handler = create_requirement_handler(args.candidate, args.confirmation_db,
        os.environ.get('REQUIREMENT_REVIEW_USER'), os.environ.get('REQUIREMENT_REVIEW_PASSWORD'), bundle_path=args.bundle, role_accounts=accounts)
    server = ThreadingHTTPServer((args.host, args.port), handler)
    print(f'Review server: http://{args.host}:{server.server_port}/', flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == '__main__':
    main()
