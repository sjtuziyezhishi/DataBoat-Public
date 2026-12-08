"""Create private single-admin pilot configuration locally; never print tokens."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import secrets
import time
from authorization import instant, Directory
from backend_connection_api import private_json
from gateway import Actor


def main():
    p=argparse.ArgumentParser()
    p.add_argument('--actor',required=True,help='私有JSON: tenant/app/open_id')
    p.add_argument('--directory',help='可选：使用权威管理员目录；省略则为显式单人测试绑定')
    p.add_argument('--out-dir',required=True)
    p.add_argument('--backend-root',required=True)
    p.add_argument('--department',choices=('pilot','comparison'),help='省略时由原后端使用默认测试部门')
    p.add_argument('--valid-until',required=True,help='负责人确认的带时区有效期，不延长后端授权')
    p.add_argument('--port',type=int,default=8769)
    args=p.parse_args();os.umask(0o077)
    if not 1024<=args.port<=65535 or instant(args.valid_until)<=time.time():raise ValueError('端口或有效期无效')
    actor=private_json(args.actor)
    if set(actor)!={'tenant','app','open_id'} or not all(isinstance(v,str) and v.strip() for v in actor.values()):raise ValueError('身份字段无效')
    directory=Path(args.directory).resolve() if args.directory else None
    if directory and Directory(directory).resolve(Actor(**actor))['role']!='admin':raise PermissionError('该ID不在负责人管理员名单')
    target=Path(args.out_dir).resolve();backend=Path(args.backend_root).resolve()
    if backend==target or backend in target.parents or 'migration' in target.parts:raise ValueError('配置不可写入后端或migration')
    names=['backend-api-policy.json','backend-api-client.json','service.backend-api.json']
    if any((target/n).exists() for n in names):raise FileExistsError('已有配置，拒绝覆盖')
    target.mkdir(parents=True,exist_ok=True,mode=0o700);target.chmod(0o700)
    token=secrets.token_urlsafe(48)
    policy={'actor':actor,'token_sha256':hashlib.sha256(token.encode()).hexdigest(),'valid_until':args.valid_until,
            'directory':str(directory) if directory else None,'backend_root':str(backend),'database':'backend-api-jobs.sqlite',
            'backend_subject':'local-test:ADMIN','backend_department':args.department}
    client={'url':'http://127.0.0.1:'+str(args.port),'token':token,'actor':actor}
    if not directory:client.update(single_admin_test=True,valid_until=args.valid_until)
    service={'FEISHU_TENANT_ID':actor['tenant'],'GATEWAY_DB':'frontend-api-jobs.sqlite',
             'BRIDGE_MODE':'backend-api','BACKEND_API_CONFIG':'backend-api-client.json'}
    if directory:service['FEISHU_DIRECTORY']=str(directory)
    for name,value in zip(names,(policy,client,service)):
        with (target/name).open('x',encoding='utf-8') as f:json.dump(value,f,ensure_ascii=False,indent=2)
        (target/name).chmod(0o600)
    print(json.dumps({'prepared':True,'files':names,'tokens_printed':False},ensure_ascii=False))

if __name__=='__main__':main()
