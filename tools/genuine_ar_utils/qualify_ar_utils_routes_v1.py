"""Versioned genuine ar-utils POSIX regression adapter. No pytest/mocks/network."""
import argparse
import collections
import hashlib
import json
import os
from html.parser import HTMLParser
from pathlib import Path
import stat
import sys
import types
from urllib.parse import parse_qs, urljoin, urlsplit

MANIFEST_SHA = "e70442d199f4d90550abb566dc0c7aed9b38e051fdaeb83d3c704530961c1fa1"
CAP = 4 * 1024 * 1024
SCOPE = "actual original/current/final candidate HTML, actual POSIX reader only"

def need(check, reason):
    if not check:
        raise ValueError(reason)

def hash_bytes(body):
    return hashlib.sha256(body).hexdigest()

def identity(s):
    return (s.st_dev,s.st_ino,s.st_mode,s.st_nlink,s.st_size,s.st_mtime_ns,s.st_ctime_ns)

def root_ok(root):
    need(root.is_absolute() and root.resolve(strict=True)==root and root.is_dir(),"unqualified input root")

def native_read(root, rel, cap, expected=None):
    root_ok(root)
    parts=Path(rel).parts
    need(parts and not Path(rel).is_absolute() and ".." not in parts,"relative input scope")
    flags=os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK
    current=os.open(root,flags|os.O_DIRECTORY)
    try:
        for name in parts[:-1]:
            child=os.open(name,flags|os.O_DIRECTORY,dir_fd=current)
            os.close(current); current=child
        fd=os.open(parts[-1],flags,dir_fd=current)
        try:
            before=os.fstat(fd)
            need(stat.S_ISREG(before.st_mode) and before.st_nlink==1 and 0<=before.st_size<=cap,"input member regularity/size")
            body=bytearray()
            while len(body)<before.st_size+1:
                part=os.read(fd,min(65536,before.st_size+1-len(body)))
                if not part:break
                body.extend(part)
            need(len(body)==before.st_size and identity(os.fstat(fd))==identity(before)
                 and identity(os.stat(parts[-1],dir_fd=current,follow_symlinks=False))==identity(before),"input member changed")
            p=root.joinpath(*parts)
            need(p.resolve(strict=True)==p and identity(p.lstat())==identity(before),"input path changed")
            raw=bytes(body)
            if expected is not None:
                need(hash_bytes(raw)==expected,"input SHA mismatch")
            return raw
        finally:
            os.close(fd)
    finally:
        os.close(current)

class ActualScript(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.matches=[]
    def handle_starttag(self,tag,attrs):
        if tag.lower()!="script":return
        sources=[v for k,v in attrs if k=="src"]
        if any(v is not None and "ar-utils" in v for v in sources):
            need(len(sources)==1 and sources[0],"ambiguous actual script source")
            self.matches.append(sources[0])

def qualify(candidate,evidence,manifest_path):
    need(os.name=="posix" and all(hasattr(os,k) for k in ("O_DIRECTORY","O_NOFOLLOW","O_NONBLOCK")),
         "real POSIX descriptor support required")
    root_ok(candidate);root_ok(evidence)
    manifest=native_read(manifest_path.parent,manifest_path.name,CAP,MANIFEST_SHA)
    m=json.loads(manifest)
    need(m["version"]=="genuine-ar-utils-route-evidence-v1","manifest version")
    # Execute exact content-bound genuine production reader, not a test double;
    # never import arbitrary checkout modules or mounted user data.
    module_body=native_read(candidate,"cdr_dashboard_ar_utils.py",CAP,m["candidate_module_sha256"])
    server_body=native_read(candidate,"cdr_dashboard_server.py",CAP,m["candidate_server_sha256"])
    module=types.ModuleType("cdr_dashboard_ar_utils")
    module.__file__=str(candidate/"cdr_dashboard_ar_utils.py")
    exec(compile(module_body,module.__file__,"exec"),module.__dict__)
    asset_root=evidence/"assets"
    root_ok(asset_root)
    need({p.name for p in asset_root.iterdir()}=={entry["name"] for entry in m["assets"]},"exact asset membership")
    assets={}
    for entry in m["assets"]:
        body=native_read(asset_root,entry["name"],CAP,entry["sha256"])
        need(len(body)==entry["bytes"],"asset length")
        assets[entry["sha256"]]=body
    need(len(assets)==3,"three real assets")
    expected=collections.Counter((row["scope"],row["html"],row["path"],row["query"],row["actual_digest"])
                                 for row in m["expected_html_rows"])
    observed=[]; native_html=0
    for entry in m["html"]:
        rel=entry["scope"]+"/"+entry["path"]
        body=native_read(evidence,rel,CAP,entry["sha256"])
        need(len(body)==entry["bytes"],"HTML length")
        parser=ActualScript();parser.feed(body.decode("utf-8"));parser.close()
        need(len(parser.matches)==1,"actual ar-utils script count")
        html=entry["path"]
        route=html.removesuffix("index.html") if html.endswith("index.html") else html
        for mount in ("/","/site/"):
            u=urlsplit(urljoin(mount+route.removeprefix("site/"),parser.matches[0]))
            need(not u.scheme and not u.netloc and not u.fragment,"actual local route")
            selection=module.select_ar_utils_asset(u.path,parse_qs(u.query,keep_blank_values=True))
            need(selection is not None,"actual route selection")
            filename,digest,size=selection
            need(digest in assets and len(assets[digest])==size,"actual selection evidence")
            observed.append((entry["scope"],html,u.path,u.query,digest))
            actual=module.read_verified_ar_utils(asset_root,selection)
            need(actual==assets[digest] and hash_bytes(actual)==digest,"native full HTML asset")
            native_html+=1
    need(native_html==66 and collections.Counter(observed)==expected,"actual original/current/final route multiset")
    direct=0; negative_bytes=0
    for path in m["direct_paths"]:
        selection=module.select_ar_utils_asset(path,{})
        need(selection is not None,"actual direct digest selection")
        actual=module.read_verified_ar_utils(asset_root,selection)
        need(actual==assets[selection[1]],"native complete direct asset")
        direct+=1
        for digest,body in assets.items():
            if digest==selection[1]:continue
            try:module.verify_ar_utils_bytes(selection,body)
            except ValueError:negative_bytes+=1
            else:raise ValueError("different genuine asset incorrectly accepted")
    need(direct==6 and negative_bytes==12,"native direct/actual cross-body checks")
    negative_select=0
    for row in m["actual_prior_cross_asset_requests"]:
        u=urlsplit(row["path"])
        need(not u.scheme and not u.netloc and not u.fragment and row["status"]==400,"actual prior refusal scope")
        try:module.select_ar_utils_asset(u.path,parse_qs(u.query,keep_blank_values=True))
        except module.InvalidArUtilsVersion:negative_select+=1
        else:raise ValueError("different genuine digest stamp accepted")
    need(negative_select==12,"actual prior distinct digest selector refusals")
    generic=0
    for entry in m["assets"]:
        try:module.reject_generic_ar_utils_target(asset_root/entry["name"])
        except FileNotFoundError:generic+=1
        else:raise ValueError("actual asset admitted to generic path")
    need(generic==3,"generic exact three asset guards")
    # Rehash inputs after native operation, so receipt cannot borrow precheck only.
    need(native_read(candidate,"cdr_dashboard_ar_utils.py",CAP,m["candidate_module_sha256"])==module_body
         and native_read(candidate,"cdr_dashboard_server.py",CAP,m["candidate_server_sha256"])==server_body,"candidate changed")
    for entry in m["html"]:
        native_read(evidence,entry["scope"]+"/"+entry["path"],CAP,entry["sha256"])
    for entry in m["assets"]:
        need(native_read(asset_root,entry["name"],CAP,entry["sha256"])==assets[entry["sha256"]],"asset changed")
    print(json.dumps({"status":"PASS_GENUINE_AR_UTILS_POSIX_SCOPE_ONLY","scope":SCOPE,
        "manifest_sha256":MANIFEST_SHA,"module_sha256":hash_bytes(module_body),
        "server_sha256":hash_bytes(server_body),"actual_html_members":len(m["html"]),
        "native_html_reads":native_html,"native_direct_reads":direct,
        "genuine_cross_asset_body_refusals":negative_bytes,"genuine_cross_asset_selector_refusals":negative_select,
        "generic_protected_asset_refusals":generic,"http_server_executed":False,
        "broader_ci_or_release_admission":False},sort_keys=True))

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--candidate-root",type=Path,required=True)
    parser.add_argument("--evidence-root",type=Path,required=True)
    parser.add_argument("--manifest",type=Path,required=True)
    args=parser.parse_args()
    try:qualify(args.candidate_root,args.evidence_root,args.manifest)
    except Exception as exc:
        print(json.dumps({"status":"HOLD","exception_type":type(exc).__name__,
                          "scope":SCOPE,"broader_ci_or_release_admission":False}),file=sys.stderr)
        return 2
    return 0

if __name__=="__main__":
    raise SystemExit(main())
