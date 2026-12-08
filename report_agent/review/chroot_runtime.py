"""Explicit root-owned, unprivileged minimal reviewer runtime for containers."""
from pathlib import Path
import os,re,shutil,stat,subprocess,sys,tempfile


def chroot_arguments(argv, root):
    if ('--ephemeral' not in argv or '--ignore-user-config' not in argv
            or '--profile' in argv or argv[argv.index('--sandbox')+1]!='read-only'):
        raise ValueError('review must be ephemeral, profile-free and read-only')
    inner=list(argv[1:])
    inner[inner.index('-C')+1]='/review'
    inner[inner.index('--output-schema')+1]='/input/output.schema.json'
    output=Path(inner[inner.index('--output-last-message')+1]).name
    inner[inner.index('--output-last-message')+1]='/output/'+output
    return ['chroot','--userspec=65534:65534',str(root),'/runtime/codex',*inner]


def run_chroot(runner,argv,*,binary,auth_file,input_text,cwd,env,timeout_seconds):
    if sys.platform!='linux' or os.geteuid()!=0:
        raise OSError('minimal reviewer chroot requires Linux root launcher')
    binary=Path(binary).resolve();auth_file=Path(auth_file).resolve()
    with binary.open('rb') as stream:
        if stream.read(4)!=b'\x7fELF':raise ValueError('native ELF reviewer required')
    schema=Path(argv[argv.index('--output-schema')+1]).resolve()
    output=Path(argv[argv.index('--output-last-message')+1]).resolve()
    if output.parent!=schema.parent/'review-output' or not auth_file.is_file():
        raise ValueError('private per-call review paths required')
    output.parent.mkdir(mode=0o700,exist_ok=True)
    if any(output.parent.iterdir()):raise ValueError('review output must be empty')
    with tempfile.TemporaryDirectory(prefix='evoquery-review-root-') as temporary:
        root=Path(temporary);root.chmod(0o755)
        def copy(source,destination,mode=0o444,owner=False):
            target=root/destination.lstrip('/');target.parent.mkdir(parents=True,exist_ok=True)
            for parent in target.parents:
                if parent == root:break
                if parent.name!='codex-home':parent.chmod(0o755)
            shutil.copyfile(source,target);target.chmod(mode)
            if owner:os.chown(target,65534,65534)
        copy(binary,'/runtime/codex',0o555)
        libraries=subprocess.run(['ldd',str(binary)],capture_output=True,text=True,timeout=10)
        if libraries.returncode and 'not a dynamic executable' not in libraries.stderr+libraries.stdout and 'statically linked' not in libraries.stderr+libraries.stdout:
            raise OSError('review native runtime dependency discovery failed')
        for name in set(re.findall(r'(/[A-Za-z0-9_./+:-]+)',libraries.stdout)):
            if Path(name).is_file():copy(name,name,0o555)
        for name in ('/etc/resolv.conf','/etc/nsswitch.conf','/etc/ssl/certs/ca-certificates.crt'):
            if Path(name).is_file():copy(name,name)
        for name in ('review','codex-home','output','tmp'):
            path=root/name;path.mkdir();os.chown(path,65534,65534);path.chmod(0o700)
        copy(auth_file,'/codex-home/auth.json',0o400,True)
        copy(schema,'/input/output.schema.json')
        (root/'dev').mkdir();os.mknod(root/'dev/null',stat.S_IFCHR|0o666,os.makedev(1,3))
        # Rust current_exe() requires this readlink on Linux. Do not mount host
        # procfs: expose only the executable's fixed in-root path, no host PIDs.
        (root/'proc/self').mkdir(parents=True)
        (root/'proc/self/exe').symlink_to('/runtime/codex')
        command=chroot_arguments(argv,root);command[0]=shutil.which('chroot') or '/usr/sbin/chroot'
        selected={k:v for k,v in env.items() if k.upper() in {'HTTP_PROXY','HTTPS_PROXY','ALL_PROXY','NO_PROXY','LANG','LC_ALL'}}
        selected.update(PATH='/runtime',HOME='/review',CODEX_HOME='/codex-home',TMPDIR='/tmp')
        result=runner.run(command,input_text=input_text,cwd=root,env=selected,timeout_seconds=timeout_seconds)
        produced=root/'output'/output.name
        if produced.is_symlink():raise ValueError('review output cannot be a symlink')
        if produced.is_file():
            if produced.stat().st_nlink!=1 or produced.stat().st_size>10_000_000:
                raise ValueError('review output must be a bounded single-link file')
            with output.open('xb') as stream:stream.write(produced.read_bytes())
        return result
