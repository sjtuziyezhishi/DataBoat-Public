"""HTML report demo or authenticated service using the established engine."""
import argparse
import json
import runpy
import sys
from pathlib import Path

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--demo', action='store_true', help='Synthetic local fixture, no company or model access')
    mode.add_argument('--config', type=Path, help='Private existing portal configuration')
    mode.add_argument('--job', type=Path, help='Private HTML generation job')
    parser.add_argument('--live', action='store_true')
    parser.add_argument('--stage', choices=['all','prepare','generate','render'], default='all')
    parser.add_argument('--output', type=Path, default=Path('var/demo'))
    parser.add_argument('--port', type=int, default=18871)
    parser.add_argument('--check-config', action='store_true', help='Validate the private config without starting the service')
    args = parser.parse_args()
    if args.check_config and args.config is None:
        parser.error('--check-config requires --config')
    if args.demo:
        from report_agent.requirements.demo import build_demo
        print(json.dumps(build_demo(args.output, approve=True), ensure_ascii=False))
    elif args.job:
        from core.framework import run_html
        print(json.dumps(run_html(args.job, stage=args.stage, live=args.live), ensure_ascii=True))
    else:
        script = Path(__file__).resolve().parents[2] / 'scripts/serve_html_portal.py'
        sys.argv = [str(script), '--config', str(args.config), '--port', str(args.port)]
        if args.check_config:
            sys.argv.append('--check-config')
        runpy.run_path(str(script), run_name='__main__')

if __name__ == '__main__':
    main()
