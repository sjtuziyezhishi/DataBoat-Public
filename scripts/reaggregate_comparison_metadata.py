"""Recompute applicability metadata from pinned files; execute no queries."""
import argparse
import json
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from report_agent.evaluation.comparison_metadata import write_metadata_overlay


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--job',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args(argv)
    try:value=write_metadata_overlay(args.job,args.output)
    except (ValueError,OSError,KeyError,TypeError) as error:
        parser.exit(2,'Comparison metadata unavailable: '+type(error).__name__+'\n')
    print(json.dumps({'output':str(args.output),'metadata':value['recomputed_metadata'],
        'query_executed':False,'new_score_measurement':False}))


if __name__=='__main__':main()
