"""Build private review pages from an explicit release configuration; no DB access."""
import argparse
import json
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from report_agent.review.site import build_review_site
from report_agent.review.publication import build_registered_site


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--archive-root', type=Path)
    parser.add_argument('--report-id')
    parser.add_argument('--report-name')
    parser.add_argument('--adopt-existing',action='store_true',help='Register an exact existing site without modifying it')
    args = parser.parse_args()
    if any((args.archive_root,args.report_id,args.report_name)):
        if not all((args.archive_root,args.report_id,args.report_name)):
            parser.error('Registered builds require archive-root, report-id and report-name together')
        result = build_registered_site(args.config,args.output,args.archive_root,args.report_id,args.report_name,args.adopt_existing)
    else:
        if args.adopt_existing:
            parser.error('adopt-existing requires report registration')
        result = build_review_site(args.config, args.output)
    print(json.dumps({key: value for key, value in result.items() if key != 'files'}, ensure_ascii=False))


if __name__ == '__main__':
    main()
