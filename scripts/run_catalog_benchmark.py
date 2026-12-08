"""Run a private source-only sequential migration benchmark."""
import argparse
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from report_agent.evaluation.catalog_batch import run_batch

if __name__ == '__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--job',required=True,type=Path)
    parser.add_argument('--phase',choices=['generate','evaluate','all'],default='all')
    args=parser.parse_args()
    run_batch(args.job,phase=args.phase)
