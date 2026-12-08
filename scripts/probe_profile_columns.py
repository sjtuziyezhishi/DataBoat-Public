"""Fixed metadata only through an existing private loopback database profile."""
import argparse,json,os,sys
from dataclasses import replace
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from report_agent.connectors.profiles import load_profiles,resolve_profile
from report_agent.connectors.profile_metadata import probe_profile_columns


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--profiles',type=Path,required=True)
    p.add_argument('--profile',required=True);p.add_argument('--database')
    p.add_argument('--tables',nargs='+',required=True);p.add_argument('--output',type=Path,required=True)
    p.add_argument('--include-storage',action='store_true')
    a=p.parse_args()
    if a.output.exists():raise ValueError('Choose a new private receipt path')
    profile=resolve_profile(load_profiles(a.profiles),a.profile)
    if a.database:profile=replace(profile,database=a.database)
    try:result={'state':'measured','capture':probe_profile_columns(profile,a.tables,include_storage=a.include_storage),'database_modified':False}
    except Exception as e:result={'state':'unavailable','error_type':type(e).__name__,'database_modified':False}
    a.output.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
    with a.output.open('x',encoding='utf8') as f:
        os.chmod(a.output,0o600);json.dump(result,f,ensure_ascii=False,indent=2)
    print(json.dumps({'state':result['state'],'columns':len(result.get('capture',{}).get('rows',[])),'database_modified':False}))
    return 0 if result['state']=='measured' else 1


if __name__=='__main__':raise SystemExit(main())
