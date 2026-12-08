"""Run real default models through three formal APIs over an explicit local fixture driver."""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from core.experiments.model_tasks import run_three_entry_model_experiment


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manifest',required=True,type=Path)
    parser.add_argument('--live',action='store_true')
    args=parser.parse_args()
    result=run_three_entry_model_experiment(args.manifest,live=args.live)
    print(json.dumps(result,ensure_ascii=False))
    if result['state'] not in {'prepared','complete'}:
        raise SystemExit(1)


if __name__=='__main__':
    main()
