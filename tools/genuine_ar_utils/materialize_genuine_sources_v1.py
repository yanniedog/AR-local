"""Genuine public source materialization for the dormant reader evidence workflow.
Only exact pinned Git blobs, one direct TLS GET per original, no credentials/redirect.
"""
import argparse,hashlib,http.client,json,os,pathlib,ssl,subprocess,sys,time
from urllib.parse import quote

MANIFEST_SHA="e70442d199f4d90550abb566dc0c7aed9b38e051fdaeb83d3c704530961c1fa1"
PATCH_SHA="36277d6ccdb7aa9014d93b44c1010eaccee110b01e17dbe95eab4b3ebc117e60"
HOST="raw.githubusercontent.com"
REPO="/yanniedog/AustralianRates/"
ORIGINALS=25
CAP=512*1024
START=time.monotonic()
def need(v,label):
    if not v:raise ValueError(label)
def sha(b):return hashlib.sha256(b).hexdigest()
def git_blob(b):return hashlib.sha1(b"blob "+str(len(b)).encode()+b"\0"+b).hexdigest()
def deadline():
    left=100-(time.monotonic()-START);need(left>0,"materializer time");return left
def local_read(p,h,maxsize):
    need(p.is_absolute() and p.resolve(strict=True)==p and p.is_file() and p.stat().st_nlink==1
         and p.stat().st_size<=maxsize,"source package custody")
    b=p.read_bytes();need(sha(b)==h,"source package digest");return b
def safe_path(root,rel):
    p=pathlib.PurePosixPath(rel)
    need(not p.is_absolute() and len(p.parts)>0 and ".." not in p.parts and "." not in p.parts,"member path")
    q=root.joinpath(*p.parts)
    need(q.is_relative_to(root),"member outside scratch")
    return q
def put(root,rel,b):
    p=safe_path(root,rel);p.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
    need(p.parent.resolve(strict=True)==p.parent,"member parent identity")
    with p.open("xb") as f:f.write(b);f.flush();os.fsync(f.fileno())
    return p
def acquire(entry,source_path,received,seen):
    commit=entry["commit"]
    need(type(commit) is str and len(commit)==40 and all(c in "0123456789abcdef" for c in commit),"exact public commit")
    parts=pathlib.PurePosixPath(source_path).parts
    need(len(parts)>1 and parts[0]=="site" and ".." not in parts,"exact site path")
    key=(commit,source_path)
    need(key not in seen and len(seen)<ORIGINALS,"one exact original acquisition")
    seen.add(key)
    n=entry["bytes"];need(type(n) is int and 0<n<=CAP and received+n<CAP,"bounded bytes")
    path=REPO+commit+"/"+"/".join(quote(part,safe="") for part in parts)
    c=http.client.HTTPSConnection(HOST,443,timeout=min(4,deadline()),context=ssl.create_default_context())
    try:
        c.request("GET",path,headers={"Accept-Encoding":"identity","Connection":"close","User-Agent":"AR-genuine-reader-evidence/1"})
        q=c.getresponse()
        need(q.status==200 and q.getheader("Content-Encoding","identity")=="identity","remote status/encoding")
        length=q.getheader("Content-Length");need(length is None or (length.isdigit() and int(length)==n),"declared length")
        body=bytearray()
        while len(body)<=n:
            deadline()
            part=q.read(min(65536,n+1-len(body)))
            if not part:break
            body.extend(part)
        b=bytes(body)
        need(len(b)==n and sha(b)==entry["sha256"] and git_blob(b)==entry["blob"],"actual public Git blob identity")
        return b
    finally:c.close()

def main():
    p=argparse.ArgumentParser();p.add_argument("--manifest",type=pathlib.Path,required=True);p.add_argument("--patch",type=pathlib.Path,required=True);p.add_argument("--evidence-root",type=pathlib.Path,required=True);args=p.parse_args()
    root=args.evidence_root
    need(root.is_absolute() and root.parent.resolve(strict=True)==root.parent and not root.exists(),"fresh exact evidence root")
    raw=local_read(args.manifest,MANIFEST_SHA,65536);patch=local_read(args.patch,PATCH_SHA,16384)
    m=json.loads(raw)
    need(len(m["assets"])==3 and len(m["html"])==33,"exact manifest counts")
    root.mkdir(mode=0o700);need(root.resolve(strict=True)==root and root.stat().st_uid==os.getuid(),"owned evidence root")
    received=0;seen=set();current={}
    for entry in m["assets"]:
        b=acquire(entry,entry["original_path"],received,seen);received+=len(b)
        put(root,"assets/"+entry["name"],b)
    for entry in m["html"]:
        if entry["commit"] is None:continue
        b=acquire(entry,entry["path"],received,seen);received+=len(b)
        put(root,entry["scope"]+"/"+entry["path"],b)
        if entry["scope"]=="main_actual_html":current[entry["path"]]=b
    need(len(seen)==ORIGINALS and len(current)==11,"all exact originals")
    final=root/"v2_final_candidate_html"
    for path,body in current.items():put(final,path,body)
    patch_path=root.parent/"reviewed-final-html.patch"
    need(not patch_path.exists(),"patch custody")
    with patch_path.open("xb") as f:f.write(patch);f.flush();os.fsync(f.fileno())
    # Apply exact reviewed patch in isolated non-repository final candidate root.
    # No git checkout/push/config inheritance and no actual repo mutation.
    env={"PATH":"/usr/bin:/bin","HOME":str(root.parent),"GIT_CONFIG_NOSYSTEM":"1",
         "GIT_CONFIG_GLOBAL":"/dev/null","GIT_CONFIG_SYSTEM":"/dev/null","GIT_OPTIONAL_LOCKS":"0"}
    for options in (["--check"],[]):
        subprocess.run(["/usr/bin/git","-c","core.autocrlf=false","apply","--no-index",*options,str(patch_path)],
                       cwd=final,env=env,check=True,timeout=min(5,deadline()),capture_output=True)
    for entry in m["html"]:
        path=safe_path(root,entry["scope"]+"/"+entry["path"])
        need(path.resolve(strict=True)==path and path.stat().st_nlink==1 and path.stat().st_size==entry["bytes"]
             and sha(path.read_bytes())==entry["sha256"],"all original/final hash proof")
    for entry in m["assets"]:
        path=safe_path(root,"assets/"+entry["name"])
        need(path.resolve(strict=True)==path and path.stat().st_nlink==1 and sha(path.read_bytes())==entry["sha256"],"all assets proof")
    expected={"assets/"+x["name"] for x in m["assets"]}|{x["scope"]+"/"+x["path"] for x in m["html"]}
    need({p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()}==expected,"exact evidence membership")
    print(json.dumps({"status":"PASS_GENUINE_PUBLIC_SOURCE_MATERIALIZED_ONLY","actual_originals":len(seen),
                      "actual_received_bytes":received,"exact_final_candidate_members":11,
                      "manifest_sha256":MANIFEST_SHA,"patch_sha256":PATCH_SHA,"release_admission":False},sort_keys=True))
if __name__=="__main__":
    try:main()
    except Exception as exc:
        print(json.dumps({"status":"HOLD","exception_type":type(exc).__name__,"release_admission":False}),file=sys.stderr)
        raise SystemExit(2)
