"""Run any DataBoat application with one administrator-owned framework config."""
import argparse
import json
from pathlib import Path
from core.framework import Framework

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config',required=True)
    parser.add_argument('--task',required=True)
    parser.add_argument('--live',action='store_true')
    parser.add_argument('--resume',action='store_true',help='Resume an input-identical report_migration checkpoint')
    args=parser.parse_args()
    options={'live':args.live}
    if args.resume:
        task=json.loads(Path(args.task).read_text(encoding='utf-8-sig'))
        if not isinstance(task,dict) or task.get('application')!='report_migration':
            parser.error('--resume is only supported for report_migration')
        options['resume']=True
    print(json.dumps(Framework(args.config).run(args.task,**options),ensure_ascii=True))

if __name__=='__main__':
    main()
