"""Freeze existing CPT/SQL for offline reproduction; never generates a new review round."""
import argparse,json,sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from report_agent.reporting.case_rebuild import export_case

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--source',type=Path,required=True);p.add_argument('--candidate',type=Path,required=True)
    p.add_argument('--report-id',required=True);p.add_argument('--output',type=Path,required=True)
    p.add_argument('--first-review-config',type=Path);p.add_argument('--model-settings',type=Path);a=p.parse_args()
    settings=json.loads(a.model_settings.read_text(encoding='utf-8-sig')) if a.model_settings else None
    print(export_case(a.source,a.candidate,a.report_id,a.output,review_config=a.first_review_config,model_settings=settings))

if __name__=='__main__':main()
