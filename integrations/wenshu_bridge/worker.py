"""Executed by the external interpreter; only reads the existing backend tree."""
import contextlib
import dataclasses
from datetime import date, datetime, timezone
from decimal import Decimal
import io
import json
import math
from pathlib import Path
import re
import sys


def native_with_definitions(request, config_path):
    """Opt-in composition using current server-owned repository versions."""
    sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
    from core.semantics.consumer_definitions import retrieve_business_knowledge, assert_current_definition_snapshot
    from integrations.wenshu_bridge.semantic_provider import BusinessDefinitionProvider, FORMAT
    from integrations.wenshu_bridge.native_semantic_adapter import make_adapter_agent_class
    from integrations.wenshu_bridge.semantic_provider import PREFIX
    from wenshu.v2.agent import Agent
    from wenshu.v2.tools import Tools
    from wenshu.v2.semantics import SemanticLibrary
    import hashlib
    path=Path(config_path)
    if not path.is_absolute() or path.stat().st_size>65536:
        raise ValueError('Invalid administrator semantic configuration')
    config=json.loads(path.read_text(encoding='utf8'))
    if not isinstance(config,dict) or set(config)!={'database','context'}:
        raise ValueError('Invalid administrator semantic configuration fields')
    database=Path(config['database'])
    if not database.is_absolute() or not database.is_file():
        raise ValueError('Current business definition repository required')
    context=config['context']
    snapshot=retrieve_business_knowledge(database,context)
    if snapshot['conflicts']:
        raise ValueError('Current business definition conflict requires administrator resolution')
    def current_guard():
        assert_current_definition_snapshot(database,context,snapshot['entries'],snapshot['conflicts'])
    def namespace_guard():
        # The native library's own document enumeration, without search/embedding.
        documents=SemanticLibrary().documents()
        for document in documents:
            if not isinstance(document,dict) or not isinstance(document.get('id'),str):
                raise ValueError('Native semantic document identity changed')
            if document['id'].startswith(PREFIX):
                raise ValueError('Native semantic namespace collision')
    # The parent BridgeClient owns this entire directory and also cleans it after
    # killing a timed-out worker. A worker-owned temp directory would survive SIGKILL.
    export=path.parent/'definitions.json'
    try:
        with export.open('x',encoding='utf8') as stream:
            json.dump(dict(format=FORMAT,report_context=context,
                entries=snapshot['entries'],conflicts=[]),stream,ensure_ascii=False)
        export.chmod(0o600)
        provider=BusinessDefinitionProvider(export,hashlib.sha256(export.read_bytes()).hexdigest(),
            report_context=context,current_guard=current_guard)
        Adapter=make_adapter_agent_class(Agent,Tools,namespace_guard=namespace_guard)
        agent=Adapter(question=request['question'],subject=request['subject'],
            department_id=request['department_id'],session_id=request['session_id'],
            execute=True,diagnostic=False,semantic_provider=provider)
        result=agent.run(False)
        if not isinstance(result,dict) or 'databoat_semantic_delivery' in result:
            raise ValueError('Native semantic delivery namespace collision')
        return {**result,'databoat_semantic_delivery':dict(
            snapshot_sha256=provider.snapshot_sha256,events=provider.consumption_metadata,
            business_approved=False)}
    finally:
        export.unlink(missing_ok=True)


def safe(value, depth=0, seen=None):
    if depth > 30:
        raise ValueError('result nesting too deep')
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if isinstance(value, (Decimal, Path)):
        return str(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    seen = set() if seen is None else seen
    if id(value) in seen:
        raise ValueError('cyclic backend result')
    seen.add(id(value))
    try:
        if dataclasses.is_dataclass(value) and not isinstance(value, type):
            return {f.name: safe(getattr(value, f.name), depth + 1, seen) for f in dataclasses.fields(value)}
        if isinstance(value, dict):
            if not all(isinstance(key, str) for key in value):
                raise ValueError('result keys must be strings')
            return {key: safe(item, depth + 1, seen) for key, item in value.items()}
        if isinstance(value, (tuple, list)):
            return [safe(item, depth + 1, seen) for item in value]
        # Avoid repr/str of unknown objects: they may expose credentials.
        return {'unsupported_type': type(value).__name__}
    finally:
        seen.remove(id(value))


def main():
    try:
        raw_request = sys.stdin.read(1024 * 1024 + 1)
        if len(raw_request) > 1024 * 1024:
            raise ValueError('IPC request exceeds 1 MiB character limit')
        request = json.loads(raw_request)
        if not isinstance(request, dict) or set(request) != {'question', 'subject', 'department_id', 'session_id', 'expires_at'}:
            raise ValueError('invalid request fields')
        question = request['question']
        if not isinstance(question, str) or not question.strip() or len(question) > 32000 or '\x00' in question:
            raise ValueError('invalid question')
        if not isinstance(request['subject'], str) or not re.fullmatch(r'local-test:DEMO01:feishu:[0-9a-f]{64}', request['subject']):
            raise ValueError('invalid subject')
        if request['department_id'] not in ('pilot', 'comparison'):
            raise ValueError('invalid department')
        session = request['session_id']
        if session is not None and (not isinstance(session, str) or not session.strip() or len(session) > 512 or any(ord(c) < 32 for c in session)):
            raise ValueError('invalid session')
        expiry = datetime.fromisoformat(request['expires_at'])
        if expiry.utcoffset() is None or datetime.now(timezone.utc) >= expiry:
            raise ValueError('pilot expired')
        sys.dont_write_bytecode = True
        sys.path.insert(0, str(Path(sys.argv[1]).resolve()))
        # Backend chatter cannot corrupt the IPC channel or leak via stderr.
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            if len(sys.argv)==3:
                result=native_with_definitions(request,sys.argv[2])
            elif len(sys.argv)==2:
                from wenshu.v2.agent import ask
                result = ask(question=question, subject=request['subject'], department_id=request['department_id'], session_id=session, execute=True, diagnostic=False, background_followup=False)
            else:
                raise ValueError('Invalid administrator worker arguments')
        result = safe(result)
        if not isinstance(result, dict):
            raise ValueError('backend result must be a record')
        envelope = {'ok': True, 'result': result}
    except Exception:
        envelope = {'ok': False, 'error': 'backend call or serialization failed; no automatic replay'}
    print(json.dumps(envelope, ensure_ascii=True, allow_nan=False))


if __name__ == '__main__':
    main()
