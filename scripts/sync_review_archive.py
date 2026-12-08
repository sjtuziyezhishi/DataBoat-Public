"""Incrementally archive registered report feedback; never modifies source stores."""
import argparse
import json
from pathlib import Path
import sys
import time
from datetime import datetime, timezone
import os
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from report_agent.review.archive import sync_sources


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--registry', required=True, type=Path)
    parser.add_argument('--root', required=True, type=Path)
    parser.add_argument('--watch-seconds', type=int, default=0)
    args = parser.parse_args()
    if args.watch_seconds and args.watch_seconds < 2:
        parser.error('Watch interval must be at least two seconds')
    last_message = None
    while True:
        try:
            sources = json.loads(args.registry.read_text(encoding='utf-8-sig'))
            results = sync_sources(args.root, sources)
            message = {'status':'ok','sources': len(sources), 'added': sum(r['added'] for r in results), 'reports': results}
        except Exception as error:
            if not args.watch_seconds:
                raise
            message = {'status':'error','error_type':type(error).__name__,'original_stores_modified':False}
        args.root.mkdir(parents=True,exist_ok=True)
        fd, temporary = tempfile.mkstemp(dir=args.root)
        try:
            with os.fdopen(fd,'w',encoding='utf8') as stream:
                json.dump({**message,'checked_at':datetime.now(timezone.utc).isoformat()},stream,ensure_ascii=False)
            os.replace(temporary,args.root/'sync-status.json')
        finally:
            Path(temporary).unlink(missing_ok=True)
        if message != last_message:
            print(json.dumps(message,ensure_ascii=True),flush=True)
            last_message = message
        if not args.watch_seconds:
            return
        time.sleep(args.watch_seconds)


if __name__ == '__main__':
    main()
