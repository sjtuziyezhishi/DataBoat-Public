"""Hash-verified, self-contained review releases; no credentials or opinion store."""
import ast
import gzip
import hashlib
import io
import json
from pathlib import Path, PurePosixPath
import tarfile


def standalone_server():
    statements=[]
    for name in ('versions.py','portal.py','live_viewer.py','runtime.py'):
        tree=ast.parse(Path(__file__).with_name(name).read_text(encoding='utf-8-sig'))
        for node in tree.body:
            if isinstance(node, ast.ImportFrom) and (node.module or '').startswith('report_agent.'):
                continue
            if isinstance(node, ast.If) and ast.unparse(node.test)=="__name__ == '__main__'":
                continue
            statements.append(node)
    statements.extend(ast.parse("if __name__ == '__main__': main()").body)
    source=ast.unparse(ast.fix_missing_locations(ast.Module(body=statements,type_ignores=[])))+'\n'
    compile(source,'server.py','exec')
    return source.encode('utf8')


def _digest(content):return hashlib.sha256(content).hexdigest()


def package_review_release(site, archive):
    site,archive=Path(site).resolve(),Path(archive).resolve()
    if archive.exists() or archive.is_relative_to(site):raise ValueError('Use a new archive outside site root')
    manifest=json.loads((site/'build-manifest.json').read_text(encoding='utf8'))
    expected=manifest['files']
    actual={p.relative_to(site).as_posix() for p in site.rglob('*') if p.is_file()}
    if actual != set(expected)|{'build-manifest.json'}:raise ValueError('Site contains unlisted files, possibly private runtime material')
    payload={'app/server.py':standalone_server()}
    for name in sorted(actual):
        path=site/name
        if path.is_symlink() or not path.resolve().is_relative_to(site):raise ValueError('Symlink assets cannot be published')
        if path.suffix.lower() in {'.db','.sqlite','.sqlite3','.env'}:raise ValueError('Private store cannot be published')
        content=path.read_bytes()
        if name in expected and _digest(content)!=expected[name]:raise ValueError('Asset changed after build')
        payload['site/'+name]=content
    receipt={'format':'evoquery.review-release.v1','files':{name:_digest(data) for name,data in payload.items()},
             'candidate_sha256':manifest['candidate_sha256'],'questions':manifest['questions'],
             'credentials_included':False,'review_database_included':False}
    payload['release-manifest.json']=json.dumps(receipt,ensure_ascii=False,indent=2).encode('utf8')
    archive.parent.mkdir(parents=True,exist_ok=True)
    with archive.open('xb') as output, gzip.GzipFile(fileobj=output,mode='wb',filename='',mtime=0) as compressed, tarfile.open(fileobj=compressed,mode='w') as tar:
        for name,content in sorted(payload.items()):
            entry=tarfile.TarInfo(name);entry.size=len(content);entry.mode=0o644
            tar.addfile(entry,io.BytesIO(content))
    return {**receipt,'archive_sha256':_digest(archive.read_bytes())}


def stage_review_release(archive, destination):
    """Verify and unpack to a NEW directory, without changing any running service."""
    destination=Path(destination).resolve()
    if destination.exists():raise ValueError('Refusing to overwrite a release or runtime store')
    payload={}
    with tarfile.open(archive,'r:gz') as tar:
        total=0
        for entry in tar:
            path=PurePosixPath(entry.name)
            if (not entry.isfile() or path.is_absolute() or '..' in path.parts or '\\' in entry.name
                    or entry.name in payload or not (entry.name.startswith(('site/','app/')) or entry.name=='release-manifest.json')):
                raise ValueError('Invalid release member')
            total+=entry.size
            if entry.size>128*1024*1024 or total>256*1024*1024:raise ValueError('Release exceeds staging size budget')
            payload[entry.name]=tar.extractfile(entry).read()
    manifest=json.loads(payload['release-manifest.json'])
    if manifest.get('format')!='evoquery.review-release.v1' or set(payload)!=(set(manifest['files'])|{'release-manifest.json'}):
        raise ValueError('Invalid release manifest')
    if not all(_digest(payload[name])==sha for name,sha in manifest['files'].items()):raise ValueError('Release checksum mismatch')
    compile(payload['app/server.py'],'server.py','exec')
    destination.mkdir(parents=True)
    for name,content in payload.items():
        path=destination/name;path.parent.mkdir(parents=True,exist_ok=True);path.write_bytes(content)
    return {'verified':True,'files':len(manifest['files']),'candidate_sha256':manifest['candidate_sha256'],
            'service_restarted':False,'review_database_modified':False}
