"""Prepare fresh synthetic E3 jobs only; does not invoke models or enterprise data."""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from core.experiments.model_tasks import prepare_three_entry_model_experiment


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',required=True,type=Path)
    parser.add_argument('--model',required=True)
    parser.add_argument('--codex-home',required=True,type=Path)
    parser.add_argument('--workspace',required=True,type=Path)
    args=parser.parse_args()
    result=prepare_three_entry_model_experiment(args.output,model=args.model,codex_home=args.codex_home,workspace=args.workspace)
    print(json.dumps({'manifest':result['manifest'],'paid_model_called':False,'enterprise_database_accessed':False}))


if __name__=='__main__':
    main()
