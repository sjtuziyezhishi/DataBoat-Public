"""Check private, loopback database profiles with fixed permission/catalog SELECTs."""
import argparse,json,sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from report_agent.connectors.profiles import load_profiles,resolve_profile,verify_profile


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--profiles',required=True,type=Path);parser.add_argument('--profile')
    parser.add_argument('--driver',default='ODBC Driver 18 for SQL Server')
    args=parser.parse_args();profiles=load_profiles(args.profiles)
    if args.profile:profiles=(resolve_profile(profiles,args.profile),)
    failed=False
    for profile in profiles:
        try:result=verify_profile(profile,driver=args.driver)
        except Exception as error:result={'profile_id':profile.id,'connected':False,'error_type':type(error).__name__};failed=True
        print(json.dumps(result,ensure_ascii=False))
    return 1 if failed else 0


if __name__=='__main__':raise SystemExit(main())
