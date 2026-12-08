"""Generate a new U9 CPT through the single-model C agent from a private job."""
import argparse,json,sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from core.framework import run_migration as generate_report

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--job',required=True,type=Path)
    parser.add_argument('--live',action='store_true',help='Actually call the configured Codex model; consumes tokens')
    parser.add_argument('--resume',action='store_true',help='Continue only an input-identical checkpoint')
    args=parser.parse_args();result=generate_report(args.job,live=args.live,resume=args.resume)
    print(json.dumps(result,ensure_ascii=False))
    if result['state']=='generation_blocked' and not result.get('report_delivered'):raise SystemExit(1)
