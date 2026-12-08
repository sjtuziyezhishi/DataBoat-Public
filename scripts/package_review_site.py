"""Create an immutable site + standalone server archive; excludes private stores."""
import argparse,json,sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from report_agent.review.release import package_review_release
if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--site',required=True,type=Path);parser.add_argument('--output',required=True,type=Path)
    args=parser.parse_args();result=package_review_release(args.site,args.output)
    print(json.dumps({key:value for key,value in result.items() if key!='files'}))
