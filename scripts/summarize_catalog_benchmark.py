"""Export private completed catalog receipts as JSON, CSV and Markdown."""
import argparse
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from report_agent.evaluation.catalog_report import export_catalog_report

if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    result = export_catalog_report(args.run, args.output)
    print({'state': result['state'], 'scheduled_cases': result['scheduled_cases'],
           'delivered_cases': result['delivered_cases'], 'field_accuracy': result['field_accuracy']})
