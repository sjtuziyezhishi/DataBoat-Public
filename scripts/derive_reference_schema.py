"""Derive a conditional authored interface; no SQL or model is executed."""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from report_agent.evaluation.conditional_native_schema import write_schema_evidence


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--native-job', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        record = write_schema_evidence(args.native_job, args.output)
    except (ValueError, OSError, KeyError, TypeError) as error:
        parser.exit(2, 'Conditional schema evidence unavailable: ' + type(error).__name__ + '\n')
    print(json.dumps({'reference_schema_evidence': record, 'values_available': False,
                      'execution_verified': False, 'comparison_authorized': False}))


if __name__ == '__main__':
    main()
