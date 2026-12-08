"""Portable review-service entry point; secrets stay in the deployment environment."""
import argparse
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
from report_agent.review.portal import ReviewPortalConfig, create_handler
from report_agent.review.live_viewer import with_live_viewer


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, help='Private JSON environment settings; never put under site root')
    parser.add_argument('--site', type=Path, help='Override static site directory for this immutable release')
    parser.add_argument('--port', type=int, default=8765)
    args=parser.parse_args(argv)
    if not 1 <= args.port <= 65535:parser.error('Invalid listening port')
    env=dict(os.environ)
    if args.config:env.update(json.loads(args.config.read_text(encoding='utf-8-sig')))
    if args.site:env['REVIEW_ROOT']=str(args.site.resolve())
    config=ReviewPortalConfig.from_env(env)
    root=config.root.resolve()
    if config.database.resolve().is_relative_to(root):
        parser.error('Review database must be outside the downloadable site')
    if args.config and args.config.resolve().is_relative_to(root):
        parser.error('Login configuration must be outside the downloadable site')
    manifest_path=root/'build-manifest.json'
    manifest=json.loads(manifest_path.read_text(encoding='utf8')) if manifest_path.is_file() else {}
    declared_template=manifest.get('native_template')
    credentials=env.get('REVIEW_LIVE_CREDENTIALS')
    if credentials and (not declared_template or env.get('REVIEW_LIVE_TEMPLATE')!=declared_template):
        parser.error('FineReport template does not match the current site build manifest')
    if declared_template and not credentials:
        parser.error('Site advertises native preview but REVIEW_LIVE_CREDENTIALS is not configured')
    config.database.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    handler=create_handler(config)
    if credentials:
        path=Path(credentials).resolve()
        if path.is_relative_to(root) or not path.is_file():parser.error('FineReport credentials must be an existing private file')
        template=env.get('REVIEW_LIVE_TEMPLATE')
        if not template:parser.error('Set REVIEW_LIVE_TEMPLATE explicitly when enabling native preview')
        companions=env.get('REVIEW_LIVE_COMPANIONS',[])
        if isinstance(companions,str):companions=json.loads(companions)
        if not isinstance(companions,list) or not all(isinstance(x,str) for x in companions):parser.error('Invalid companion template list')
        initial_parameters=manifest.get('native_parameters',{})
        if not isinstance(initial_parameters,dict) or set(initial_parameters)&{'viewlet','op'}:
            parser.error('Invalid native preview parameters')
        handler=with_live_viewer(handler,path,template=template,companion_templates=companions,initial_parameters=initial_parameters)
    ThreadingHTTPServer(('127.0.0.1',args.port),handler).serve_forever()
