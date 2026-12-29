"""Public-safe receipt custody; existing raw genuine predicates run in GitHub.
Canonical protected workflow #910 is pinned; actual run/receipt proof remains required.
"""
import base64,hashlib,http.client,io,json,os,re,ssl,stat,time,zipfile
from pathlib import Path
from datetime import date
import genuine_app as G
REPO="yanniedog/AR-app"; REPO_ID=1298725796
SHA40=re.compile("[0-9a-f]{40}"); SHA64=re.compile("[0-9a-f]{64}")
PHASES=("cold","old","new","restart")
REFUSALS={"stale":"Selected payload revision is stale; retaining verified data",
"old_body_new_head":"Selected payload manifest binding mismatch","new_body_old_head":"Selected payload manifest binding mismatch"}
# Independently read canonical protected workflow #910, main 691eb4b75396e2cbfeee3bfe1005c60a62a76c67.
# Never infer this trust root from a caller-supplied receipt.
TRUSTED_ROUTE={'path': '.github/workflows/genuine-shipping-reader.yml', 'workflow_id': 472278707, 'workflow_blob': '8250f6ab73464f4630298bdec8e66c8d9e816eaa', 'workflow_sha256': '57c1ad491700ae7e2a1035ea0416eb270e22c3a7a20aaeaf4453485b05ee0d50', 'event': 'workflow_dispatch', 'job_key': 'native', 'job_name': 'Genuine same-day shipping reader', 'runner_labels': ['ubuntu-latest'], 'verify_step': 'Verify genuine native reader and refusal chain', 'upload_step': 'Upload only verified public reader receipt', 'artifact_prefix': 'genuine-shipping-reader-'}
need=G.need
def route():
    need(TRUSTED_ROUTE is not None,"reviewed protected shipping-reader workflow not commissioned")
    return TRUSTED_ROUTE
def sha(b):return hashlib.sha256(b).hexdigest()
def positive(n):return type(n) is int and n>0
def shape(x,keys):return isinstance(x,dict) and set(x)==set(keys)
def load(raw):
    def pairs(rows):
        d={}
        for k,v in rows:
            need(k not in d,"duplicate receipt field");d[k]=v
        return d
    def constant(_):raise G.Hold("non-finite receipt field")
    x=json.loads(raw,object_pairs_hook=pairs,parse_constant=constant);need(isinstance(x,dict),"receipt object required");return x
def bounded(ref,cap):
    need(shape(ref,("path","sha256")) and SHA64.fullmatch(ref["sha256"]),"invalid receipt reference")
    p=Path(ref["path"])
    need(p.is_absolute() and p.resolve()==p and not any(v.is_symlink() for v in (p,*p.parents)),"canonical receipt path required")
    fd=os.open(p,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    try:
        a=os.fstat(fd);need(stat.S_ISREG(a.st_mode) and a.st_nlink==1 and a.st_uid==os.geteuid()
            and not a.st_mode&0o077 and 0<a.st_size<=cap,"private receipt custody/size differs")
        with os.fdopen(fd,"rb",closefd=False) as f:b=f.read(cap+1)
        ident=lambda x:(x.st_dev,x.st_ino,x.st_uid,x.st_mode,x.st_nlink,x.st_size,x.st_mtime_ns,x.st_ctime_ns)
        need(ident(a)==ident(os.fstat(fd))==ident(p.lstat()) and len(b)==a.st_size and sha(b)==ref["sha256"],"receipt identity differs")
        return b
    finally:os.close(fd)
def doc(ref,cap=1048576):return load(bounded(ref,cap))
def public_doc(suffix,ref,cap=1048576):
    # Only the fixed public GitHub API over verified TLS. No credentials,
    # proxies, redirects, browser URLs, arbitrary host, or caller digest trust.
    # The completed immutable metadata must agree with the owner-retained copy.
    retained=doc(ref,cap)
    deadline=time.monotonic()+20
    connection=http.client.HTTPSConnection("api.github.com",443,timeout=8,context=ssl.create_default_context())
    try:
        connection.request("GET","/repos/"+REPO+suffix,headers={
            "Accept":"application/vnd.github+json","User-Agent":"AR-local-verified-reader",
            "X-GitHub-Api-Version":"2022-11-28","Accept-Encoding":"identity","Connection":"close"})
        response=connection.getresponse()
        need(response.status==200 and response.getheader("Location") is None
            and response.getheader("Content-Encoding") in (None,"identity")
            and response.getheader("Link") is None,"actual complete GitHub metadata unavailable")
        length=response.getheader("Content-Length")
        need(length is None or length.isdecimal() and 0<int(length)<=cap,"GitHub metadata size exceeds bound")
        chunks=[];n=0
        while True:
            need(time.monotonic()<deadline,"actual GitHub metadata deadline")
            part=response.read1(min(65536,cap+1-n))
            if not part:break
            n+=len(part);need(n<=cap,"GitHub metadata exceeds bound");chunks.append(part)
        need(time.monotonic()<deadline and n>0 and (length is None or n==int(length)),"actual GitHub metadata length/deadline differs")
        actual=load(b"".join(chunks))
        need(actual==retained,"actual GitHub metadata differs from bound private receipt")
        return actual
    finally:connection.close()

def phase(p):
    h=p["head"]
    return {"date":p["date"],"revision":p["revision"],"manifest_sha256":p["manifest_sha256"],"index_sha256":p["index_sha256"],
    "core_sha256":p["core_sha"],"details_sha256":p["details_sha"],"details_bytes":p["details_bytes"],
    "generation_id":h["generation_id"],"bundle_sha256":h["bundle_sha256"],"manifest_url":h["manifest_url"]}
def check_result(r,app_commit,t):
    need(shape(r,("schema","result","repository","run_id","attempt","head","job_key","app_commit","apk_sha256",
        "observer_sha256","runner_sha256","revision_source_sha256","reader_stdout_sha256","phase_receipts","observations","native_result","refusals"))
        and r["schema"]=="ar-app-verified-github-reader-v1" and r["result"]=="PASS_GENUINE_NATIVE_AND_REFUSALS"
        and r["repository"]==REPO and positive(r["run_id"]) and positive(r["attempt"]) and SHA40.fullmatch(r["head"])
        and r["app_commit"]==app_commit and SHA40.fullmatch(app_commit) and r["job_key"]==t["job_key"]
        and r["native_result"]=="PASS_NATIVE_SAME_DAY_SELECTION_RETENTION" and r["observer_sha256"]==G.OBSERVER_SHA
        and r["runner_sha256"]=="fca5e075bd1da84fe3928613470abbe5516e54d3e5deaacbc56baa401a32b9ae" and r["refusals"]==REFUSALS
        and all(SHA64.fullmatch(r[k]) for k in ("apk_sha256","revision_source_sha256","reader_stdout_sha256"))
        and shape(r["phase_receipts"],PHASES) and all(SHA64.fullmatch(x) for x in r["phase_receipts"].values())
        and len(set(r["phase_receipts"].values()))==4,"actual reader result or receipt identities differ")
    o=r["observations"];need(shape(o,("old","new","restart")),"same-day phases absent")
    for p in o.values():
        need(shape(p,("date","revision","manifest_sha256","index_sha256","core_sha256","details_sha256","details_bytes","generation_id","bundle_sha256","manifest_url"))
            and date.fromisoformat(p["date"]).isoformat()==p["date"] and positive(p["revision"]) and positive(p["details_bytes"])
            and p["details_bytes"]<=64*1024*1024 and re.fullmatch("[A-Za-z0-9_.-]{1,128}",p["generation_id"])
            and all(SHA64.fullmatch(p[k]) for k in ("manifest_sha256","index_sha256","core_sha256","details_sha256","bundle_sha256")),
            "public phase identity differs")
        need(p["manifest_url"]==f"https://github.com/yanniedog/AR-local/releases/download/app-payload-{p['date']}-r{p['revision']:06d}/manifest.json","public edition URL differs")
    need(o["old"]["date"]==o["new"]["date"] and o["old"]["revision"]<o["new"]["revision"]
        and o["old"]["manifest_sha256"]!=o["new"]["manifest_sha256"] and o["old"]["index_sha256"]!=o["new"]["index_sha256"]
        and o["restart"]==o["new"],"same-day advance or restart retention differs")
def emit(binding,*,app_commit,checked):
    """Call only in the protected real job; emit no native data/paths/PIDs."""
    t=route();e=os.environ
    need(e.get("GITHUB_ACTIONS")=="true" and e.get("GITHUB_REPOSITORY")==REPO and e.get("GITHUB_REPOSITORY_ID")==str(REPO_ID)
        and e.get("GITHUB_REF")=="refs/heads/main" and e.get("GITHUB_EVENT_NAME")==t["event"] and e.get("GITHUB_JOB")==t["job_key"]
        and e.get("GITHUB_WORKFLOW_REF")==REPO+"/"+t["path"]+"@refs/heads/main"
        and e.get("GITHUB_WORKFLOW_SHA")==e.get("GITHUB_SHA") and SHA40.fullmatch(e.get("GITHUB_SHA","")),"actual GitHub context differs")
    result=G.validate_native_phase_chain(binding,app_commit=app_commit,checked=checked)
    G.validate_reader_refusals(binding,app_commit=app_commit,checked=checked)
    refs={p:binding["phases"][p]["receipt"] for p in PHASES}
    actual={p:G.load(checked(refs[p]),refs[p]["sha256"]) for p in PHASES}; reader=binding["production_reader"]
    out={"schema":"ar-app-verified-github-reader-v1","result":"PASS_GENUINE_NATIVE_AND_REFUSALS","repository":REPO,
    "run_id":int(e["GITHUB_RUN_ID"]),"attempt":int(e["GITHUB_RUN_ATTEMPT"]),"head":e["GITHUB_SHA"],"job_key":e["GITHUB_JOB"],
    "app_commit":app_commit,"apk_sha256":result["apk_sha256"],"observer_sha256":binding["observer"]["sha256"],"runner_sha256":reader["runner"]["sha256"],
    "revision_source_sha256":reader["revision_source"]["sha256"],"reader_stdout_sha256":reader["stdout"]["sha256"],
    "phase_receipts":{p:refs[p]["sha256"] for p in PHASES},"observations":{p:phase(actual[p]) for p in PHASES if p!="cold"},
    "native_result":result["result"],"refusals":REFUSALS}
    check_result(out,app_commit,t);return out
def one(rows,predicate,message):
    matches=[x for x in rows if predicate(x)];need(len(matches)==1,message);return matches[0]
def complete(document,key):
    rows=document.get(key);need(isinstance(rows,list) and document.get("total_count")==len(rows) and 0<len(rows)<=100
        and len({x.get("id") for x in rows})==len(rows),"complete actual GitHub response required");return rows
def validate_github_reader_receipt(binding,*,app_commit,checked):
    # Existing normal owner activation queue only (not PrivateNetwork canary or rollback).
    # Direct public metadata authenticates the owner-retained ZIP digest. No native replay or credentials.
    t=route()
    need(shape(binding,("kind","run","jobs","artifacts","workflow_source","archive"))
        and binding["kind"]=="verified-github-reader-v1","receipt custody schema differs")
    selected=doc(binding["run"])
    need(positive(selected.get("id")),"actual run identifier required")
    run=public_doc("/actions/runs/"+str(selected["id"]),binding["run"])
    need(run.get("id")==selected["id"],"actual run identifier differs")
    need(positive(run.get("id")) and positive(run.get("run_attempt")) and SHA40.fullmatch(run.get("head_sha",""))
        and run.get("event")==t["event"] and run.get("head_branch")=="main" and run.get("workflow_id")==t["workflow_id"]
        and run.get("path") in (t["path"],t["path"]+"@main",t["path"]+"@refs/heads/main") and run.get("status")=="completed" and run.get("conclusion")=="success"
        and all(run.get(k,{}).get("id")==REPO_ID and run.get(k,{}).get("full_name")==REPO for k in ("repository","head_repository")),
        "actual reviewed run identity differs")
    wf=public_doc("/contents/"+t["path"]+"?ref="+run["head_sha"],binding["workflow_source"])
    need(wf.get("path")==t["path"] and wf.get("type")=="file" and wf.get("encoding")=="base64" and wf.get("sha")==t["workflow_blob"]
        and wf.get("html_url")==f"https://github.com/{REPO}/blob/{run['head_sha']}/{t['path']}","exact-head workflow identity differs")
    content=base64.b64decode("".join(wf["content"].split()),validate=True)
    need(len(content)==wf["size"] and sha(content)==t["workflow_sha256"]
        and hashlib.sha1(b"blob "+str(len(content)).encode()+bytes([0])+content).hexdigest()==t["workflow_blob"],"trusted workflow bytes differ")
    job=one(complete(public_doc("/actions/runs/"+str(run["id"])+"/attempts/"+str(run["run_attempt"])+"/jobs?per_page=100",binding["jobs"],4194304),"jobs"),lambda x:x.get("name")==t["job_name"],"unique native job required")
    need(positive(job.get("id")) and job.get("run_id")==run["id"] and job.get("run_attempt")==run["run_attempt"]
        and job.get("head_sha")==run["head_sha"] and job.get("status")=="completed" and job.get("conclusion")=="success"
        and job.get("runner_group_name")=="GitHub Actions" and re.fullmatch("GitHub Actions [0-9]+",job.get("runner_name",""))
        and job.get("labels")==t["runner_labels"],"actual native job/runner identity differs")
    steps=job.get("steps");need(isinstance(steps,list) and len(steps)<=100 and len({x.get("number") for x in steps})==len(steps),"actual steps differ")
    order=[]
    for name in (t["verify_step"],t["upload_step"]):
        s=one(steps,lambda x:x.get("name")==name,"unique trusted step required")
        need(positive(s.get("number")) and s.get("status")=="completed" and s.get("conclusion")=="success","actual trusted step failed");order.append(s["number"])
    need(order[0]<order[1],"upload before native verification")
    a=one(complete(public_doc("/actions/runs/"+str(run["id"])+"/artifacts?per_page=100",binding["artifacts"],4194304),"artifacts"),lambda x:x.get("name")==t["artifact_prefix"]+str(run["run_attempt"]),"unique attempt artifact required")
    w=a.get("workflow_run",{});archive=bounded(binding["archive"],131072)
    need(positive(a.get("id")) and a.get("expired") is False and a.get("size_in_bytes")==len(archive) and a.get("digest")=="sha256:"+sha(archive)
        and w.get("id")==run["id"] and w.get("head_sha")==run["head_sha"] and w.get("head_branch")=="main"
        and w.get("repository_id")==REPO_ID and w.get("head_repository_id")==REPO_ID,"actual GitHub ZIP custody differs")
    with zipfile.ZipFile(io.BytesIO(archive)) as z:
        m=z.infolist();need(len(m)==1 and m[0].filename=="reader-receipt.json" and not m[0].is_dir()
            and not m[0].flag_bits&1 and stat.S_IFMT(m[0].external_attr>>16) in (0,stat.S_IFREG)
            and 0<m[0].file_size<=65536,"ZIP must contain only bounded public receipt")
        with z.open(m[0]) as f:raw=f.read(65537)
        need(len(raw)==m[0].file_size,"ZIP receipt size differs")
    r=load(raw);check_result(r,app_commit,t)
    need((r["run_id"],r["attempt"],r["head"])==(run["id"],run["run_attempt"],run["head_sha"]),"receipt run/attempt/head differs")
    return {"result":"PASS_VERIFIED_GITHUB_READER_CUSTODY","run_id":run["id"],"run_attempt":run["run_attempt"],
        "job_id":job["id"],"artifact_id":a["id"],"receipt_sha256":sha(raw),"app_commit":app_commit}
