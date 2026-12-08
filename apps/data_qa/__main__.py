"""Run trusted shared QA jobs, or an explicitly labelled offline bridge mock."""
import argparse
from datetime import datetime, timedelta, timezone
import json
from integrations.feishu.identity import Identity, IdentityResolver, PilotMapping
from integrations.wenshu_bridge import BridgeClient


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument('--mock', action='store_true')
    modes.add_argument('--job', help='Administrator-owned private QA job JSON')
    parser.add_argument('--live', action='store_true')
    parser.add_argument('--question')
    parser.add_argument('--session-id')
    args = parser.parse_args()
    if args.job:
        if not args.live:
            parser.error('--job requires explicit --live for model and read-only database access')
        if args.question is not None or args.session_id is not None:
            parser.error('job identity and question must come from the trusted job configuration')
        from core.framework import run_qa
        try:
            result = run_qa(args.job, live=True)
        except (ValueError, PermissionError, OSError, KeyError) as exc:
            parser.error('QA job could not be loaded or authorized (' + type(exc).__name__ + ')')
        print(json.dumps(result, ensure_ascii=True))
        return
    if args.live:
        parser.error('--live requires a trusted --job')
    if not args.question:
        parser.error('--mock requires --question')
    identity = Identity('mock-tenant', 'mock-app', 'mock-user')
    resolver = IdentityResolver([PilotMapping(identity, 'pilot', datetime.now(timezone.utc) + timedelta(minutes=5))])
    try:
        result = BridgeClient(mock=True).ask(args.question, resolver.resolve(identity), session_id=args.session_id)
    except ValueError as exc:
        parser.error(str(exc))
    print(json.dumps(result, ensure_ascii=True))


if __name__ == '__main__':
    main()
