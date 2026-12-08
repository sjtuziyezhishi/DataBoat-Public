"""Generate a new overlay, never modify the upstream reference checkout."""
import argparse,json,sys
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from report_agent.ontology.codex_provider import write_overlay

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--upstream',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args()
    source=(args.upstream/'auto_ontology/utils/llm_invoke.py').resolve()
    output=args.output.resolve()
    if output.is_relative_to(args.upstream.resolve()):parser.error('output cannot be inside reference upstream')
    try:receipt=write_overlay(source,output)
    except Exception as exc:
        print(json.dumps({'status':'incomplete','error_type':type(exc).__name__}));return 2
    print(json.dumps({'status':'overlay_generated','upstream_runtime_exercised':False,**receipt}));return 0

if __name__=='__main__':raise SystemExit(main())
