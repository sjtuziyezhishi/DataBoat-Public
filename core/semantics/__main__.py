"""Explicit private knowledge administration: python -m core.semantics --help."""
import argparse
import json
from pathlib import Path

from .service import SemanticRepository
from .validation import bounded_json


def _read_json(path, *, byte_limit=65536):
    source = Path(path)
    if source.stat().st_size > byte_limit:
        raise ValueError('Knowledge JSON byte budget exceeded')

    def nonfinite(value):
        raise ValueError('Knowledge JSON numbers must be finite')

    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError('Duplicate knowledge JSON keys are not allowed')
            result[key] = value
        return result

    return bounded_json(json.loads(source.read_text(encoding='utf-8-sig'),
                                    parse_constant=nonfinite, object_pairs_hook=pairs),byte_limit=byte_limit)


def main(argv=None):
    parser = argparse.ArgumentParser(description='Private scoped knowledge; approvals are explicit human operator assertions.')
    parser.add_argument('--db', required=True, help='Private shared knowledge SQLite path')
    commands = parser.add_subparsers(dest='command', required=True)
    commands.add_parser('init', help='Initialize an empty private shared store')
    commands.add_parser('stats', help='Integrity and counts only')
    diagnose = commands.add_parser('diagnose', help='Readonly storage and exact-context retrieval readiness; no private contents')
    diagnose.add_argument('--context', required=True)
    for action in ('backup', 'export'):
        command=commands.add_parser(action)
        command.add_argument('--output', required=True)
    propose = commands.add_parser('propose', help='Append unapproved proposed knowledge from private JSON')
    propose.add_argument('--entry', required=True)
    adoption=commands.add_parser('adopt-confirmed',help='Validate evidence-bound original business definitions; dry run unless --apply')
    adoption.add_argument('--bundle',required=True)
    adoption.add_argument('--apply',action='store_true')
    definitions=commands.add_parser('retrieve-definitions',help='Retrieve approved business definitions within an explicit report scope')
    definitions.add_argument('--context',required=True)
    definitions.add_argument('--output',required=True,help='Fresh private JSON output; contents are never printed')
    for name in ('approve', 'revoke'):
        command = commands.add_parser(name)
        command.add_argument('--entry-id', required=True)
        command.add_argument('--reviewer', required=True)
        command.add_argument('--role', choices=['finance', 'it'], required=True)
        if name == 'approve':
            command.add_argument('--proposal-sha256')
        else:
            command.add_argument('--entry-sha256')
            command.add_argument('--reason', required=True)
    history = commands.add_parser('history')
    history.add_argument('--entry-id', required=True)
    retrieve = commands.add_parser('retrieve', help='Retrieve under trusted private source/org/schema/date/scope JSON')
    retrieve.add_argument('--context', required=True)
    retrieve.add_argument('--used-at', default='semantic_cli_retrieval')
    retrieve.add_argument('--input-sha256')
    args = parser.parse_args(argv)
    try:
        if args.command not in {'propose','init','diagnose'} and not Path(args.db).is_file():
            raise ValueError('Declared private knowledge database is unavailable')
        entry = _read_json(args.entry) if args.command == 'propose' else None
        context = _read_json(args.context) if args.command in {'retrieve','diagnose','retrieve-definitions'} else None
        repo = SemanticRepository(args.db, readonly=args.command == 'history') if args.command not in {'stats','backup','export','diagnose','adopt-confirmed','retrieve-definitions'} else None
        if args.command in {'init','stats'}:
            from .archive import repository_stats
            result = repository_stats(args.db)
        elif args.command == 'diagnose':
            from .diagnostics import diagnose_repository
            result = diagnose_repository(args.db, context)
        elif args.command == 'backup':
            from .archive import backup_repository
            result = backup_repository(args.db,args.output)
        elif args.command == 'export':
            from report_agent.knowledge.repository import export_repository
            from types import SimpleNamespace
            result = export_repository(SimpleNamespace(path=str(Path(args.db).resolve())),args.output)
        elif args.command == 'propose':
            result = repo.propose(entry)
        elif args.command == 'adopt-confirmed':
            from .definitions import BusinessDefinitionRepository
            receipt=BusinessDefinitionRepository(args.db).adopt(_read_json(args.bundle,byte_limit=4*1024*1024),apply=args.apply)
            result={key:receipt[key] for key in ('format','bundle_sha256','applied','added','existing','business_approved','physical_execution_approved') if key in receipt}
            result['definition_count']=len(receipt['entries'])
        elif args.command == 'retrieve-definitions':
            from .definitions import BusinessDefinitionRepository
            receipt=BusinessDefinitionRepository(args.db,readonly=True).retrieve(context,record_use=False)
            target=Path(args.output)
            with target.open('x',encoding='utf8') as stream:
                json.dump(receipt,stream,ensure_ascii=False,indent=2,allow_nan=False)
            target.chmod(0o600)
            result={'definition_count':len(receipt['entries']),'conflict_count':len(receipt['conflicts']),'sha256':receipt['sha256']}
        elif args.command == 'approve':
            result = repo.approve(args.entry_id, reviewer=args.reviewer, role=args.role,
                                  proposal_sha256=args.proposal_sha256)
        elif args.command == 'revoke':
            result = repo.revoke(args.entry_id, reviewer=args.reviewer, role=args.role,
                                 reason=args.reason, entry_sha256=args.entry_sha256)
        elif args.command == 'history':
            import sqlite3
            try:
                result = repo.history(args.entry_id)
            except sqlite3.DatabaseError as exc:
                raise ValueError('Knowledge schema unavailable; run diagnose --context FILE') from exc
        else:
            result = repo.retrieve(context, used_at=args.used_at, input_sha256=args.input_sha256)
    except (ValueError, TypeError, OSError, RecursionError) as exc:
        parser.exit(2, f'{exc}\n')
    print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
