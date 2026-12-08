"""Copy archived answers into a new private, unapproved implementation workset."""
import argparse,json,sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from report_agent.review.feedback_workset import prepare_workset

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--archive',type=Path,required=True);p.add_argument('--output',type=Path,required=True)
    p.add_argument('--parent-sha256',required=True);p.add_argument('--candidate-sha256',required=True);a=p.parse_args()
    print(json.dumps(prepare_workset(a.archive,a.output,a.parent_sha256,a.candidate_sha256),ensure_ascii=False))

if __name__=='__main__':main()
