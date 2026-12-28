"""Materialize one exact standalone bundle into the existing root stage_input format.

Ordinary owner, actual Git objects, no remote network, no root or live writes.
The generated directory is the single owner-private input to the trusted root
stager; it has no hooks, alternates, worktree pointers or arbitrary config.
"""
from __future__ import annotations
import argparse,hashlib,json,os,re,stat,subprocess,sys
from pathlib import Path
import pi_ci_release as release

def require(value,message):
    if not value:raise ValueError(message)

def git(repo,*args,local=False):
    env={'PATH':'/usr/bin:/bin','HOME':'/nonexistent','LC_ALL':'C','GIT_CONFIG_NOSYSTEM':'1','GIT_CONFIG_GLOBAL':'/dev/null','GIT_NO_REPLACE_OBJECTS':'1','GIT_NO_LAZY_FETCH':'1','GIT_OPTIONAL_LOCKS':'0','GIT_TERMINAL_PROMPT':'0'}
    result=subprocess.run(['/usr/bin/git','-c','core.hooksPath=/dev/null','-c','protocol.allow=never','-c','protocol.file.allow='+('always' if local else 'never'),'-C',str(repo),*map(str,args)],env=env,capture_output=True,timeout=300)
    require(result.returncode==0,'actual Git command failed: '+str(args[0]));return result.stdout

def build(bundle,expected_sha,commit,destination,project):
    require(os.geteuid()!=0 and project in ('ar-local','website') and release.COMMIT.fullmatch(commit) and release.HEX.fullmatch(expected_sha),'fixed ordinary release-input selection required')
    bundle=release.canonical(bundle);destination=release.canonical(destination)
    require(bundle.is_file() and not bundle.is_symlink() and release.sha(bundle)==expected_sha,'exact standalone bundle differs')
    require(not os.path.lexists(destination) and destination.parent.is_dir() and destination.parent.stat().st_uid==os.geteuid() and not destination.parent.stat().st_mode&0o077,'fresh owner-private release-input parent required')
    destination.mkdir(mode=0o700);git(destination,'init','--template=/dev/null')
    require(git(destination,'bundle','list-heads',bundle).decode().splitlines()==[commit+' HEAD'],'bundle does not identify exact commit')
    git(destination,'bundle','verify',bundle);git(destination,'fetch','--no-tags',bundle,'HEAD',local=True);git(destination,'checkout','--detach',commit)
    require(git(destination,'rev-parse','HEAD').decode().strip()==commit,'release-input checkout differs')
    require(not any(row.startswith(b'?') for row in git(destination,'rev-list','--objects','--missing=print',commit).splitlines()),'release-input has missing objects')
    # Only fixed Git metadata produced in this fresh owned directory is removed.
    # No recursive deletion outside this new staging root; no user Git state.
    meta=destination/'.git'
    for name in ('FETCH_HEAD','ORIG_HEAD','COMMIT_EDITMSG'):
        item=meta/name
        if item.exists():require(item.is_file() and not item.is_symlink(),'unexpected generated git metadata');item.unlink()
    for sub in ('logs','hooks','info'):
        folder=meta/sub
        if folder.exists():
            require(folder.is_dir() and not folder.is_symlink(),'unexpected generated git directory')
            for current,dirs,files in os.walk(folder,topdown=False,followlinks=False):
                for name in files:
                    item=Path(current)/name;require(item.is_file() and not item.is_symlink(),'unexpected generated metadata');item.unlink()
                for name in dirs:
                    item=Path(current)/name;require(item.is_dir() and not item.is_symlink(),'unexpected generated metadata');item.rmdir()
            folder.rmdir()
    # Modern Git writes optional reverse pack indices; the existing trusted
    # descriptor intentionally accepts only the actual object pack and index.
    for item in (meta/'objects'/'pack').glob('*.rev'):
        require(re.fullmatch(r'pack-[0-9a-f]{40}\.rev',item.name) and item.is_file() and not item.is_symlink() and item.with_suffix('.pack').is_file() and item.with_suffix('.idx').is_file(),'unexpected reverse pack index');item.unlink()
    (meta/'config').write_bytes(release.SAFE_GIT_CONFIG if project=='ar-local' else release.SAFE_SITE_GIT_CONFIG)
    require(not git(destination,'status','--porcelain=v1','--untracked-files=all','--ignored=matching'),'staged source contains untracked/changed paths')
    source={}
    for row in git(destination,'ls-tree','-rz','HEAD').split(b'\0'):
        if not row:continue
        head,raw_name=row.split(b'\t',1);mode,kind,obj=head.split();name=os.fsdecode(raw_name);release.relative(name)
        require(kind==b'blob' and mode in (b'100644',b'100755'),'unsupported tracked source entry')
        item=destination/name;info=item.lstat();require(stat.S_ISREG(info.st_mode) and info.st_nlink==1 and item.resolve()==item and bool(info.st_mode&0o111)==(mode==b'100755'),'source path/mode differs')
        h=hashlib.sha1();h.update(f'blob {info.st_size}\0'.encode());sha=hashlib.sha256()
        with item.open('rb') as f:
            for block in iter(lambda:f.read(1024*1024),b''):h.update(block);sha.update(block)
        require(h.hexdigest().encode()==obj,'actual copied code differs from Git object');source[name]=sha.hexdigest()
    files={}
    for folder,dirs,names in os.walk(destination,followlinks=False):
        for name in dirs:require((Path(folder)/name).resolve()==Path(folder)/name,'linked release input directory')
        for name in names:
            item=Path(folder)/name;info=item.lstat();rel=item.relative_to(destination).as_posix()
            require(stat.S_ISREG(info.st_mode) and info.st_nlink==1 and item.resolve()==item,'release input contains nonregular or linked file')
            files[rel]={'sha256':release.sha(item),'bytes':info.st_size,'mode':0o555 if info.st_mode&0o111 else 0o444}
    value={'schema':'ar-local-ci-release-v1','commit':commit,'files':files}
    release.descriptor(value,commit,source,project=project);release.verify_tree(destination,value,lambda:None,trusted=False)
    return value,source

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--bundle',required=True,type=Path);p.add_argument('--bundle-sha256',required=True);p.add_argument('--commit',required=True);p.add_argument('--destination',required=True,type=Path);p.add_argument('--project',required=True,choices=('ar-local','website'));p.add_argument('--descriptor',required=True,type=Path);a=p.parse_args()
    try:
        value,source=build(a.bundle,a.bundle_sha256,a.commit,a.destination,a.project)
        with a.descriptor.open('x',encoding='utf-8') as f:json.dump(value,f,sort_keys=True,separators=(',',':'));f.write('\n');f.flush();os.fsync(f.fileno())
        print(json.dumps({'schema':'ar-local-bundle-import-closure-v1','result':'EXACT_IMMUTABLE_RELEASE_INPUT','commit':a.commit,'project':a.project,
            'bundle_sha256':a.bundle_sha256,'object_closure':'FRESH_STANDALONE_IMPORT_VERIFIED',
            'source_files':len(source),'all_files':len(value['files']),
            'source_files_sha256':hashlib.sha256(json.dumps(source,sort_keys=True,separators=(',',':')).encode()).hexdigest(),
            'descriptor_sha256':release.sha(a.descriptor)},sort_keys=True));return 0
    except (ValueError,OSError,subprocess.SubprocessError) as e:print(json.dumps({'result':'HOLD','reason':str(e)}));return 2
if __name__=='__main__':raise SystemExit(main())
