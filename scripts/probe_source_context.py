"""Capture fixed source session metadata with the existing registered transport."""
import argparse
import json
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from report_agent.connectors.source_context import probe_source_context, probe_source_session_options
from report_agent.connectors.routed_runtime import publish_runtime
from report_agent.evaluation.registered_broker import read, view_runtime_config, make_transport
from report_agent.execution.registered_namespaces import RegisteredNamespaceCatalog


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', required=True, type=Path)
    parser.add_argument('--view-id', required=True)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--options-only', action='store_true', help='Read fixed current-session DATEFORMAT and SET options')
    args = parser.parse_args()
    if args.output.exists(): raise ValueError('Choose a new private receipt path')
    config = read(args.config)
    if args.view_id not in {view['id'] for view in config['view_contracts']}:
        raise ValueError('Registered view ID required')
    runtime, transport_config = view_runtime_config(config, args.view_id)
    transport = make_transport(runtime, transport_config, RegisteredNamespaceCatalog(runtime['registry_resources']))
    try:
        probe = probe_source_session_options if args.options_only else probe_source_context
        receipt = probe(transport, database=transport_config['database'], expected_address=runtime.get('expected_address'))
    except Exception as error:
        receipt = {'state': 'unavailable', 'error_type': type(error).__name__,
                   'database_modified': False, 'source_data_snapshot_consistency_verified': False}
    finally:
        transport.close()
    publish_runtime(args.output, receipt)
    print(json.dumps({key: receipt[key] for key in ['state', 'database_modified', 'source_data_snapshot_consistency_verified']}))
    return 0 if receipt['state'] == 'measured' else 1


if __name__ == '__main__': raise SystemExit(main())
