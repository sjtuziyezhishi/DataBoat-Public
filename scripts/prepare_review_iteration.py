"""Prepare a first/second/third review release using the shared review-site template."""
import argparse,json,sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from report_agent.review.iteration import prepare_iteration

def main():
 p=argparse.ArgumentParser(description=__doc__);p.add_argument('--config',type=Path,required=True);p.add_argument('--output',type=Path,required=True);p.add_argument('--iteration',type=int,required=True);p.add_argument('--parent-sha256');p.add_argument('--feedback-ref',action='append',default=[]);p.add_argument('--model-settings',type=Path);p.add_argument('--feedback-resolution',type=Path);p.add_argument('--feedback-archive',type=Path);a=p.parse_args()
 settings=json.loads(a.model_settings.read_text(encoding='utf-8-sig')) if a.model_settings else None
 result=prepare_iteration(a.config,a.output,a.iteration,parent_sha256=a.parent_sha256,feedback_refs=a.feedback_ref,model_settings=settings,feedback_resolution=a.feedback_resolution,feedback_archive=a.feedback_archive)
 print(json.dumps(result,ensure_ascii=False))

if __name__=='__main__':main()
