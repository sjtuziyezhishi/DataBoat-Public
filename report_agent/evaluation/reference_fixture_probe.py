"""Evaluator-only bounded source fixture probes through existing read-only gates.

Pinned source CPT/query and SQL files are private administrator inputs. A probe
never reads a candidate, scores answers, starts a service, or executes a source
programme. Aggregate observations and bounded samples have different receipts.
"""
import hashlib
import json
from pathlib import Path
import re

import sqlglot
from sqlglot import exp

from report_agent.ingestion.finereport_xml import parse_finereport_xml
from report_agent.execution.registered_namespaces import RegisteredNamespaceCatalog
from report_agent.connectors.registered_native import RegisteredNativeReadonlyTransport
from report_agent.connectors.verified_remote_routes import _capture
from .scratch_refresh import _resources, _json, _pinned
from .scratch_linked_source import OriginalLinkedSnapshotSource


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _query_kind(sql, label, max_rows):
    if not isinstance(sql,str) or len(sql.encode('utf8'))>256*1024:
        raise ValueError('Finite fixture query text required')
    trees = sqlglot.parse(sql, read='tsql')
    if len(trees) != 1 or not isinstance(trees[0], exp.Select):
        raise ValueError('One pinned SELECT fixture probe required')
    if label not in {'bounded_sample', 'aggregate_observation'}:
        raise ValueError('Explicit fixture evidence kind required')
    if type(max_rows) is not int or not 1 <= max_rows <= 2000:
        raise ValueError('Unchanged finite fixture row budget required')
    if label == 'aggregate_observation':
        tree = trees[0]
        if max_rows != 1 or any(tree.args.get(k) for k in ('group','having','distinct','offset')):
            raise ValueError('One-row ungrouped aggregate observation required')
        if not any(isinstance(node, exp.AggFunc) for value in tree.expressions for node in value.walk()):
            raise ValueError('Aggregate observation must contain an actual aggregate')
        if any(node is not tree and isinstance(node, (exp.Select, exp.SetOperation))
               and (node.args.get('limit') or node.args.get('offset')) for node in tree.walk()):
            raise ValueError('A bounded nested relation cannot prove a full-domain aggregate')
    return trees[0]


def _safe_value(value):
    from datetime import date, datetime
    from decimal import Decimal
    if value is None or isinstance(value, (str, int, bool)):
        return value
    if isinstance(value, float):
        return {'physical_type':'float','ieee_hex':value.hex()}
    if isinstance(value, bytes):
        return {'physical_type':'bytes','hex':value.hex().upper()}
    if isinstance(value, Decimal):
        return {'physical_type':'decimal','exact':str(value)}
    if isinstance(value, (date, datetime)):
        return {'physical_type':type(value).__name__,'iso':value.isoformat()}
    if isinstance(value, dict):
        return {key:_safe_value(item) for key,item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_safe_value(item) for item in value]
    raise ValueError('Unsupported fixture observation value')


def probe_reference_fixtures(job_file, output):
    """Execute pinned finite source-only observations; never authorize a score."""
    job_file = Path(job_file).resolve(); base = job_file.parent
    raw_job = job_file.read_bytes(); job = json.loads(raw_job)
    allowed = {'schema_version','purpose','source_cpt_file','source_cpt_sha256','dataset',
               'source_query_sha256','runtime_file','runtime_sha256','native_capture_file',
               'native_capture_sha256','queries'}
    if (set(job) != allowed or job['schema_version'] != 1
            or job['purpose'] != 'evaluator_reference_fixture_discovery'):
        raise ValueError('Closed evaluator-only fixture probe job required')
    raw = _pinned(base / job['source_cpt_file'], job['source_cpt_sha256'])
    nodes = [node for node in parse_finereport_xml(raw).findall('./TableDataMap/TableData')
             if node.get('name') == job['dataset']]
    if len(nodes) != 1 or _sha(nodes[0].findtext('Query','').encode()) != job['source_query_sha256']:
        raise ValueError('Original dataset/query fingerprint mismatch')
    runtime = json.loads(_pinned(base / job['runtime_file'], job['runtime_sha256']))
    if runtime.get('transport_kind') != 'registered_native_odbc' or not runtime.get('expected_address'):
        raise ValueError('Existing independently addressed registered native source required')
    capture = _capture(base / job['native_capture_file'], job['native_capture_sha256'], True)
    if capture['database'] != runtime['transport_config']['database'] or len(capture['tables']) > 20 or len(capture['rows']) > 5000:
        raise ValueError('Unchanged source metadata closure budget required')
    if not isinstance(job['queries'], list) or not 1 <= len(job['queries']) <= 20:
        raise ValueError('Finite explicit fixture query inventory required')
    plans = []; seen = set()
    metadata_rows = len(capture['rows'])
    metadata_tables = {(None,capture['database'],capture['schema'],t.casefold()) for t in capture['tables']}
    linked_captures = set()
    for item in job['queries']:
        required={'id','transport','sql_file','sql_sha256','max_rows','evidence_kind','domain_scope'}
        extra={'linked_capture_file','linked_capture_sha256','server','database'}
        expected = required | (extra if item.get('transport') == 'original_linked' else set())
        if (set(item) != expected or item.get('transport') not in {'native','original_linked'}
                or not isinstance(item['id'],str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,80}',item['id'])
                or item['id'] in seen or not isinstance(item['domain_scope'],str) or not item['domain_scope'].strip()):
            raise ValueError('Explicit unique closed fixture query records required')
        seen.add(item['id'])
        if item['transport']=='original_linked':
            key=(str(base/item['linked_capture_file']),item['linked_capture_sha256'])
            if key not in linked_captures:
                linked_capture=_capture(base/item['linked_capture_file'],item['linked_capture_sha256'],False)
                metadata_rows+=len(linked_capture['rows'])
                metadata_tables.update((item['server'],linked_capture['database'],linked_capture['schema'],t.casefold())
                                       for t in linked_capture['tables'])
                linked_captures.add(key)
            if metadata_rows>5000 or len(metadata_tables)>20:
                raise ValueError('Combined fixture metadata exceeds unchanged table20/schema5000 budget')
        sql = _pinned(base / item['sql_file'], item['sql_sha256']).decode('utf8')
        _query_kind(sql,item['evidence_kind'],item['max_rows'])
        plans.append((item,sql))
    out=Path(output);out.mkdir(mode=0o700,parents=True,exist_ok=False)
    transport = RegisteredNativeReadonlyTransport(runtime['transport_config'],
        catalog=RegisteredNamespaceCatalog(_resources(capture)))
    receipts=[]
    try:
        identity=transport.preflight()
        if any(identity.get(key)!=capture.get('identity',{}).get(key) for key in ('database','profile_id','identity_mode')):
            raise ValueError('Observed source identity differs from pinned metadata')
        address=transport.fetch("SELECT TOP (1) CONVERT(nvarchar(128), CONNECTIONPROPERTY('local_net_address')) AS local_net_address",1)
        if address != [{'local_net_address':runtime['expected_address']}]:
            raise ValueError('Observed source endpoint changed')
        for item,sql in plans:
            fetch=transport.fetch; linked=None
            if item['transport']=='original_linked':
                linked=OriginalLinkedSnapshotSource(transport,
                    capture_file=base/item['linked_capture_file'],capture_sha256=item['linked_capture_sha256'],
                    server=item['server'],database=item['database'])
                fetch=linked.fetch
            rows=fetch(sql,item['max_rows'])
            if item['evidence_kind']=='aggregate_observation' and len(rows)!=1:
                raise ValueError('Aggregate observation did not return exactly one row')
            receipt={**item,'query_sha256':_sha(sql.encode()),'rows':_safe_value(rows),'row_count':len(rows),
                'state':'measured','complete_result_or_domain_certified':False,
                'aggregate_relation_has_no_nested_transfer_limit':item['evidence_kind']=='aggregate_observation',
                'domain_scope_independently_verified':False,'database_modified':False,
                'comparison_authorized':False,'score':None}
            if linked:receipt['original_linked_receipt']=linked.last_receipt
            (out/(item['id']+'.json')).write_bytes(_json(receipt));receipts.append(receipt)
        result={'state':'fixture_source_observations_measured','job_sha256':_sha(raw_job),
            'tool_sha256':_sha(Path(__file__).read_bytes()),'probe_policy':'pinned_source_only_fixture_v1',
            'source_cpt_sha256':job['source_cpt_sha256'],'dataset':job['dataset'],
            'source_query_sha256':job['source_query_sha256'],'identity':identity,'queries':receipts,
            'database_modified':False,'company_program_executed':False,'candidate_inputs_read':False,
            'model_calls':0,'comparison_authorized':False,'business_correctness_verified':False,'score':None}
        (out/'receipt.json').write_bytes(_json(result));return result
    except Exception as error:
        (out/'failure.json').write_bytes(_json({'state':'fixture_probe_failed','error_type':type(error).__name__,
            'completed_query_ids':[r['id'] for r in receipts],'job_sha256':_sha(raw_job),
            'database_modified':False,'comparison_authorized':False,'score':None}))
        raise
    finally:
        transport.close()
