"""Export evaluator-only partial-overlap diagnostics, preserving strict scores.

Before evaluation, pin a source-only structural binding inventory:
  python scripts/export_field_diagnostics.py --preregister-source /private/source.cpt \
    --source-sha256 SHA256 --output /private/new-source-scope.json

After the generation/evaluation barrier, use --job /private/diagnostic-job.json
--output /private/new-diagnostics-directory. The JSON job contains:
  {"results": "/private/evaluation/results",
   "candidate_cpt": "/private/candidate.cpt", "candidate_sha256": "SHA256",
   "source_scope": {"file": "/private/new-source-scope.json", "sha256": "SHA256"},
   "views": [{"id": "logical-view", "source_dataset": "original-dataset"}]}

The source_scope and views entries are optional; absent bindings remain unknown.
Source-derived bindings never exclude auxiliary reference fields or create a new
primary score. Keep the pointer in the frozen pre-evaluation control to record
preregistration; this exporter does not claim to verify temporal order. All
outputs are evaluator-only and must never enter generation model context.
"""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from report_agent.evaluation.diagnostic_report import export_field_diagnostics, preregister_source_scope


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--job', type=Path)
    mode.add_argument('--preregister-source', type=Path, metavar='SOURCE_CPT')
    parser.add_argument('--source-sha256')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.preregister_source:
            if not args.source_sha256: parser.error('--source-sha256 is required for source registration')
            result = {'source_scope': preregister_source_scope(args.preregister_source, args.source_sha256, args.output),
                      'database_accessed': False, 'model_called': False, 'business_equivalence_verified': False}
        else:
            result = export_field_diagnostics(args.job, args.output)
            result = {key: result[key] for key in ('case_id', 'primary_score', 'secondary', 'database_accessed', 'model_called')}
    except (ValueError, OSError, KeyError, TypeError) as error:
        parser.exit(2, 'Diagnostic export unavailable: ' + type(error).__name__ + '\n')
    print(json.dumps(result, ensure_ascii=False))


if __name__ == '__main__':
    main()
