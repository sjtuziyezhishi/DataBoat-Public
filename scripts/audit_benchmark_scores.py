"""Re-express frozen benchmark scores and audit field scope without DB/model calls."""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from report_agent.evaluation.score_replay import audit_score_artifacts


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--job',required=True)
    parser.add_argument('--output',required=True)
    args=parser.parse_args();report=audit_score_artifacts(args.job,args.output)
    print(json.dumps({'entries':len(report['entries']),'model_calls':0,'database_calls':0,
                      'output':str(Path(args.output).resolve())}))


if __name__=='__main__':main()
