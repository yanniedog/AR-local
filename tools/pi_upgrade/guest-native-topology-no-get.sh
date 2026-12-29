#!/usr/bin/env bash
# Actual disposable ARM64 topology only, no captured data.
set -euo pipefail
umask 077
test "$#" = 3
previous=$1; queue_commit=$2; bundle_sha=$3
test "$previous" = 868b2e56075426c59add6ce45184605ae78d96bf
test "$queue_commit" = 0d2acdb235c3a19ea96ba980fbb9f3f16c04b1d7
[[ "$bundle_sha" =~ ^[0-9a-f]{64}$ ]]
test "$(id -u)" = 0
test "$(uname -m)" = aarch64
test "$(cat /proc/1/comm)" = systemd
case "$(systemd-detect-virt --vm)" in qemu|kvm) ;; *) exit 2;; esac
test "$(stat -fc %T /sys/fs/cgroup)" = cgroup2fs
test "$(id -u rehearsal)" = 1000
test "$(id -g rehearsal)" = 1000
test ! -e /srv/ar-local && test ! -L /srv/ar-local
test ! -e /etc/ar-local && test ! -e /var/lib/ar-local-drive-backup/credentials
test -f /home/rehearsal/source.bundle && test ! -L /home/rehearsal/source.bundle
test "$(sha256sum /home/rehearsal/source.bundle | cut -d' ' -f1)" = "$bundle_sha"
cloud-init status --wait
apt-get update
apt-get install -y --no-install-recommends git sudo python3
R=/srv/ar-local; prod=$R/AR-local; data=$R/data; bundle=$R/topology-source.git
owner=(runuser -u rehearsal -- env -i PATH=/usr/local/bin:/usr/bin:/bin HOME=/home/rehearsal LANG=C.UTF-8 PYTHONDONTWRITEBYTECODE=1 TZ=Australia/Hobart AR_LOCAL_PORTABLE_ROOT="$R" AR_LOCAL_DATA_ROOT="$data")
install -d -o rehearsal -g rehearsal -m 0700 "$R" "$data" "$data/state"
# Empty real runtime lock directory, NOT a capture/state fixture.
test -d "$data/state" && test ! -L "$data/state" && test -z "$(ls -A "$data/state")"
"${owner[@]}" git init --bare "$bundle"
"${owner[@]}" git --git-dir="$bundle" bundle verify /home/rehearsal/source.bundle
"${owner[@]}" git --git-dir="$bundle" fetch --no-tags /home/rehearsal/source.bundle 'refs/heads/*:refs/heads/*'
for commit in "$previous" "$queue_commit"; do "${owner[@]}" git --git-dir="$bundle" cat-file -e "$commit^{commit}"; done
"${owner[@]}" git init "$prod"
"${owner[@]}" git -C "$prod" fetch --no-tags "$bundle" "$previous"
"${owner[@]}" git -C "$prod" checkout --detach "$previous"
test "$("${owner[@]}" git -C "$prod" rev-parse HEAD)" = "$previous"
install -d -o root -g root -m 0755 /usr/local/lib/shared-pi-queue
for name in pi_shared_queue.py pi_shared_queue_store.py pi_shared_queue_policy.py pi_shared_queue_native.py pi_shared_queue_post_hooks.py pi_shared_task.py; do
  "${owner[@]}" git --git-dir="$bundle" show "$queue_commit:$name" > "/usr/local/lib/shared-pi-queue/$name"
  chown root:root "/usr/local/lib/shared-pi-queue/$name"; chmod 0644 "/usr/local/lib/shared-pi-queue/$name"
  test "$(git hash-object --no-filters "/usr/local/lib/shared-pi-queue/$name")" = "$("${owner[@]}" git --git-dir="$bundle" rev-parse "$queue_commit:$name")"
done
"${owner[@]}" git --git-dir="$bundle" show "$queue_commit:deploy/pi/pi-shared-task" > /usr/local/bin/pi-shared-task
chown root:root /usr/local/bin/pi-shared-task; chmod 0755 /usr/local/bin/pi-shared-task
test "$(git hash-object --no-filters /usr/local/bin/pi-shared-task)" = "$("${owner[@]}" git --git-dir="$bundle" rev-parse "$queue_commit:deploy/pi/pi-shared-task")"
install -d -o rehearsal -g rehearsal -m 0700 /var/lib/shared-pi-queue
# Exact real deployed units rendered, loaded/inactive only. No fake service or health.
for name in daily dashboard; do
  template="$prod/deploy/pi/ar-local-$name.service"
  case "$name" in daily) expected=5d5f26f0cba1b26be3d27780dd665ba2e4f9e848;; dashboard) expected=4e678ee02c88bb5082d821efe44c65e1bb2d8a49;; esac
  test "$("${owner[@]}" git -C "$prod" hash-object --no-filters "$template")" = "$expected"
  /usr/bin/python3 -B - "$template" "$name" <<'PYUNIT'
import os,sys
from pathlib import Path
source,name=sys.argv[1:];text=Path(source).read_text()
values={"AR_LOCAL_USER":"rehearsal","AR_LOCAL_GROUP":"rehearsal","AR_LOCAL_REPO":"/srv/ar-local/AR-local","AR_LOCAL_PORTABLE_ROOT":"/srv/ar-local","AR_LOCAL_DATA_ROOT":"/srv/ar-local/data","AR_LOCAL_HOME":"/home/rehearsal","AR_SITE_ROOT":"/srv/ar-local/australianrates"}
for key,value in values.items():text=text.replace("{{"+key+"}}",value)
assert "{{" not in text and "}}" not in text
p=Path("/etc/systemd/system/ar-local-"+name+".service")
fd=os.open(p,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o644)
with os.fdopen(fd,"w") as f:f.write(text);f.flush();os.fsync(f.fileno())
PYUNIT
done
systemctl daemon-reload
for name in daily dashboard; do
  test "$(systemctl show "ar-local-$name.service" --property=LoadState --value)" = loaded
  test "$(systemctl show "ar-local-$name.service" --property=ActiveState --value)" = inactive
  case "$(systemctl show "ar-local-$name.service" --property=UnitFileState --value)" in static|disabled) ;; *) exit 2;; esac
done
test "$(systemctl show ar-local-daily.timer --property=LoadState --value)" = not-found
test ! -e /etc/ar-local
"${owner[@]}" /usr/bin/timeout --kill-after=1s 25s /usr/bin/python3 -B - <<'PYGUARD'
import json,os,subprocess,sys
from pathlib import Path
sys.path.insert(0,"/usr/local/lib/shared-pi-queue")
from pi_shared_queue_native import native_lock_factory,legacy_host_ready
stage="native-lock-factory"
try:
    assert callable(native_lock_factory())
    stage="legacy-host-readiness";assert legacy_host_ready(set())
    stage="real-configured-lock-state";p=Path("/srv/ar-local/data/state")
    assert p.resolve()==p and p.stat().st_uid==os.geteuid() and os.access(p,os.W_OK)
    assert not os.statvfs(p).f_flag&os.ST_RDONLY and not any(p.iterdir())
    print(json.dumps({"stage":stage,"status":"PASS_ACTUAL_NATIVE_PREREQUISITES"},sort_keys=True))
except (OSError,ValueError,AssertionError,ImportError,subprocess.SubprocessError) as exc:
    print(json.dumps({"stage":stage,"status":"HOLD_ACTUAL_NATIVE_PREREQUISITES","class":type(exc).__name__},sort_keys=True));raise SystemExit(2)
PYGUARD
# Fixed literal read-only child, only under actual exclusive host lease.
install -d -o root -g root -m 0755 /usr/local/lib/ar-native-topology-observation
cat > /usr/local/lib/ar-native-topology-observation/observe.py <<'PYOBSERVE'
import json,os,re,stat,subprocess,sys
from pathlib import Path
stage="actual-child-cgroup"
try:
    assert os.geteuid()==1000 and len(sys.argv)==1
    group=Path("/proc/self/cgroup").read_text().strip()
    assert re.fullmatch(r"0::/system\.slice/ar-local-queue-task-[0-9a-f]{32}\.service",group)
    unit=group.rsplit("/",1)[-1]
    stage="actual-exclusive-queue-claim";state=Path("/var/lib/shared-pi-queue/state.json")
    assert state.resolve()==state
    fd=os.open(state,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK|os.O_CLOEXEC)
    try:
        a=os.fstat(fd);assert stat.S_ISREG(a.st_mode) and a.st_uid==os.geteuid() and a.st_nlink==1 and 0<a.st_size<=1048576
        with os.fdopen(fd,"rb",closefd=False) as stream:raw=stream.read(1048577)
        ident=lambda x:(x.st_dev,x.st_ino,x.st_uid,x.st_mode,x.st_size,x.st_nlink,x.st_mtime_ns,x.st_ctime_ns)
        assert len(raw)==a.st_size and ident(a)==ident(os.fstat(fd))==ident(state.lstat())
    finally:os.close(fd)
    sys.path.insert(0,"/usr/local/lib/shared-pi-queue")
    from pi_shared_queue_store import Store
    document=json.loads(raw);Store.validate(document)
    rows=document["jobs"];assert len(rows)==1;j=rows[0]
    assert j["unit"]==unit and j["cgroup"]==group[3:] and j["project"]=="ar-local"
    assert set(j["resources"])=={"ar-local","host"} and len(j["resources"])==2 and j["mode"]=="exclusive" and j["state"]=="running"
    pid=j["pid"];assert type(pid) is int and pid>1 and pid!=os.getpid()
    assert Path(f"/proc/{pid}/cgroup").read_text().strip()==group
    assert int(Path(f"/proc/{pid}/stat").read_text().rsplit(")",1)[1].split()[19])==j["start_ticks"]
    assert re.fullmatch(r"[0-9a-f]{32}",j["id"]) and re.fullmatch(r"[0-9a-f]{32}",j["invocation_id"])
    stage="actual-systemd-wrapper"
    props=("Id","LoadState","ActiveState","MainPID","InvocationID","ControlGroup")
    raw=subprocess.check_output(["/usr/bin/systemctl","show","--property="+",".join(props),"--",unit],timeout=5,text=True)
    info=dict(line.split("=",1) for line in raw.splitlines() if "=" in line)
    assert set(info)==set(props) and info["Id"]==unit and info["LoadState"]=="loaded" and info["ActiveState"]=="active"
    assert info["MainPID"]==str(pid) and info["InvocationID"]==j["invocation_id"] and info["ControlGroup"]==j["cgroup"]
    stage="actual-owned-native-lock";path=Path("/srv/ar-local/data/state/daily-ingest.lock")
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC|os.O_NONBLOCK)
    try:
        a=os.fstat(fd);assert stat.S_ISREG(a.st_mode) and a.st_uid==os.geteuid() and a.st_nlink==1 and 0<a.st_size<=16384
        raw=os.read(fd,16385);assert len(raw)==a.st_size
        b=os.fstat(fd);c=path.lstat()
        ident=lambda x:(x.st_dev,x.st_ino,x.st_uid,x.st_mode,x.st_size,x.st_nlink,x.st_mtime_ns,x.st_ctime_ns)
        assert ident(a)==ident(b)==ident(c);fields={}
        for line in raw.decode("ascii").splitlines():
            k,sep,value=line.partition("=");assert sep and k not in fields;fields[k]=value
        expected={"pid":str(pid),"boot_id":Path("/proc/sys/kernel/random/boot_id").read_text().strip(),"role":"shared-pi-host-task:"+j["id"],"recovery":"manual"}
        assert fields==expected and j["boot_id"]==expected["boot_id"]
        assert sorted(x.name for x in path.parent.iterdir())==["daily-ingest.lock"] and not os.statvfs(path.parent).f_flag&os.ST_RDONLY
        print(json.dumps({"status":"PASS_ACTUAL_HOST_EXCLUSIVE_NATIVE_LEASE_TOPOLOGY_ONLY","unit":unit,"job_id":j["id"],"wrapper_pid":pid,"child_pid":os.getpid(),"invocation_id":j["invocation_id"],"cgroup":group[3:],"lock_device":a.st_dev,"lock_inode":a.st_ino,"lock_owner_uid":a.st_uid,"exact_owned_manual_lease":True,"financial_input":"ABSENT_NOT_ASSESSED"},sort_keys=True))
    finally:os.close(fd)
except (OSError,ValueError,AssertionError,KeyError,TypeError,subprocess.SubprocessError) as exc:
    print(json.dumps({"status":"HOLD_ACTUAL_NATIVE_TOPOLOGY","stage":stage,"class":type(exc).__name__},sort_keys=True));raise SystemExit(2)
PYOBSERVE
chown root:root /usr/local/lib/ar-native-topology-observation/observe.py; chmod 0644 /usr/local/lib/ar-native-topology-observation/observe.py
before=$("${owner[@]}" /usr/bin/python3 /usr/local/lib/shared-pi-queue/pi_shared_queue.py status)
python3 -B -c 'import json,sys;assert json.loads(sys.argv[1])["jobs"]==[]' "$before"
# Capture only exact bounded scalar identities, never raw queue/systemd logs.
# Continue draining unknown output without retaining it. Correlation is required
# before querying the exact native unit; no unknown process is mutated.
receipt="$R/topology-native-identity.json"
cat > /usr/local/lib/ar-native-topology-observation/correlate.py <<'PYCORRELATE'
import json,os,re,sys
from pathlib import Path
receipt=Path(sys.argv[1]);assert receipt==Path("/srv/ar-local/topology-native-identity.json")
submit=[];admitted=[];children=[];total=0;lines=0;overflow=False
while True:
    line=sys.stdin.buffer.readline(4097)
    if not line:break
    total+=len(line);lines+=1
    if total>65536 or lines>128 or len(line)>4096:
        overflow=True;continue
    try:text=line.decode("utf-8").strip()
    except UnicodeError:continue
    match=re.fullmatch(r"Running as unit: (ar-local-queue-task-[0-9a-f]{32}\.service); invocation ID: ([0-9a-f]{32})",text)
    if match:submit.append(match.groups());continue
    if not text.startswith("{"):continue
    try:value=json.loads(text)
    except ValueError:continue
    if not isinstance(value,dict):continue
    if set(value)=={"job_id","project","reason"} and value["project"]=="ar-local" and value["reason"]=="admitted" and isinstance(value["job_id"],str) and re.fullmatch(r"[0-9a-f]{32}",value["job_id"]):
        admitted.append(value["job_id"])
    if value.get("status")=="PASS_ACTUAL_HOST_EXCLUSIVE_NATIVE_LEASE_TOPOLOGY_ONLY":children.append(value)
valid=False
if not overflow and len(submit)==len(admitted)==len(children)==1:
    child=children[0];unit,invocation=submit[0];job_id=admitted[0]
    keys={"status","unit","job_id","wrapper_pid","child_pid","invocation_id","cgroup","lock_device","lock_inode","lock_owner_uid","exact_owned_manual_lease","financial_input"}
    valid=(set(child)==keys and child["unit"]==unit and child["job_id"]==job_id and child["invocation_id"]==invocation
           and child["cgroup"]=="/system.slice/"+unit and child["financial_input"]=="ABSENT_NOT_ASSESSED"
           and child["exact_owned_manual_lease"] is True and child["lock_owner_uid"]==1000
           and all(type(child[k]) is int and child[k]>0 for k in ("wrapper_pid","child_pid","lock_inode"))
           and type(child["lock_device"]) is int and child["lock_device"]>=0 and child["wrapper_pid"]!=child["child_pid"])
result={"status":"PASS_CORRELATED_ACTUAL_NATIVE_IDENTITY","observation":child} if valid else {"status":"HOLD_NATIVE_IDENTITY_UNASSESSED","submit_count":len(submit),"admission_count":len(admitted),"child_count":len(children),"overflow":overflow}
fd=os.open(receipt,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
with os.fdopen(fd,"w") as f:json.dump(result,f,sort_keys=True);f.flush();os.fsync(f.fileno())
print(json.dumps(result,sort_keys=True),flush=True)
raise SystemExit(0 if valid else 2)
PYCORRELATE
chown root:root /usr/local/lib/ar-native-topology-observation/correlate.py; chmod 0644 /usr/local/lib/ar-native-topology-observation/correlate.py
rc=0
set +e
"${owner[@]}" /usr/local/bin/pi-shared-task --project ar-local --resource ar-local --resource host --mode exclusive --cpu-slots 2 --wait-timeout 10 --max-runtime 60 -- /usr/bin/python3 -I -B /usr/local/lib/ar-native-topology-observation/observe.py 2>&1 | /usr/bin/python3 -I -B /usr/local/lib/ar-native-topology-observation/correlate.py "$receipt"
pipeline=("${PIPESTATUS[@]}")
set -e
rc=${pipeline[0]}
post_rc=0
test "${pipeline[1]}" = 0 || post_rc=2
# Independent, exact transient unit and cgroup terminal readback. Only the
# correlated actual unit is queried; lost identity remains HOLD, no mutation.
if /usr/bin/python3 -I -B - "$receipt" <<'PYPOST'
import json,os,re,stat,subprocess,sys
from pathlib import Path
stage="actual-correlated-native-identity"
try:
    path=Path(sys.argv[1]);assert path==Path("/srv/ar-local/topology-native-identity.json")
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK|os.O_CLOEXEC)
    try:
        a=os.fstat(fd);assert stat.S_ISREG(a.st_mode) and a.st_uid==0 and a.st_nlink==1 and 0<a.st_size<=8192
        with os.fdopen(fd,"rb",closefd=False) as stream:raw=stream.read(8193)
        ident=lambda x:(x.st_dev,x.st_ino,x.st_uid,x.st_mode,x.st_size,x.st_nlink,x.st_mtime_ns,x.st_ctime_ns)
        assert len(raw)==a.st_size and ident(a)==ident(os.fstat(fd))==ident(path.lstat())
    finally:os.close(fd)
    record=json.loads(raw);assert record.get("status")=="PASS_CORRELATED_ACTUAL_NATIVE_IDENTITY"
    obs=record["observation"];unit=obs["unit"];inv=obs["invocation_id"];group=obs["cgroup"]
    assert re.fullmatch(r"ar-local-queue-task-[0-9a-f]{32}\.service",unit) and re.fullmatch(r"[0-9a-f]{32}",inv)
    assert group=="/system.slice/"+unit
    stage="actual-terminal-systemd-unit"
    props=("Id","LoadState","ActiveState","MainPID","ControlGroup","InvocationID")
    x=subprocess.run(["/usr/bin/systemctl","show","--all","--property="+",".join(props),"--",unit],capture_output=True,text=True,timeout=5,check=False)
    assert len(x.stdout)<=4096
    info=dict(line.split("=",1) for line in x.stdout.splitlines() if "=" in line)
    assert set(info)==set(props) and info["Id"]==unit and info["MainPID"]=="0"
    assert info["ActiveState"] in ("inactive","failed") and info["LoadState"] in ("loaded","not-found")
    assert (x.returncode==0 or (x.returncode==1 and info["LoadState"]=="not-found")) and info["ControlGroup"] in ("",group)
    assert info["InvocationID"] in ("","0"*32,inv)
    stage="actual-terminal-cgroup"
    root=Path("/sys/fs/cgroup");cg=root/group.lstrip("/")
    assert root.is_dir() and cg.parent==root/"system.slice"
    def read_bounded(p):
        fd=os.open(p,os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC)
        try:
            raw=os.read(fd,4097);assert len(raw)<=4096;return raw.decode("ascii")
        finally:os.close(fd)
    def empty_tree():
        try:st=cg.lstat()
        except FileNotFoundError:return "absent"
        assert stat.S_ISDIR(st.st_mode) and cg.resolve()==cg
        def empty_events():
            values=dict(line.split() for line in read_bounded(cg/"cgroup.events").splitlines())
            assert values["populated"]=="0"
        try:
            empty_events();n=0
            for folder,children,_ in os.walk(cg,followlinks=False,onerror=lambda e:(_ for _ in ()).throw(e)):
                n+=1;assert n<=256
                current=Path(folder);assert current.resolve()==current and all(not (current/c).is_symlink() for c in children)
                assert not read_bounded(current/"cgroup.procs").strip()
            empty_events();return "populated0-empty-members"
        except FileNotFoundError:
            assert not cg.exists();return "absent"
    closure=empty_tree()
    print(json.dumps({"status":"PASS_ACTUAL_NATIVE_UNIT_CGROUP_TERMINAL","unit":unit,"invocation_id":inv,"job_id":obs["job_id"],"LoadState":info["LoadState"],"ActiveState":info["ActiveState"],"MainPID":0,"cgroup":closure},sort_keys=True))
except (OSError,ValueError,AssertionError,KeyError,TypeError,subprocess.SubprocessError) as exc:
    print(json.dumps({"status":"HOLD_ACTUAL_NATIVE_TERMINAL_UNASSESSED","stage":stage,"class":type(exc).__name__},sort_keys=True));raise SystemExit(2)
PYPOST
then :; else post_rc=2; fi
if after=$("${owner[@]}" /usr/bin/python3 /usr/local/lib/shared-pi-queue/pi_shared_queue.py status); then
  python3 -B -c 'import json,sys;assert json.loads(sys.argv[1])["jobs"]==[]' "$after" || post_rc=2
else post_rc=2; fi
test -d "$data/state" && test ! -L "$data/state" && test -z "$(ls -A "$data/state")" || post_rc=2
for name in daily dashboard; do
  test "$(systemctl show "ar-local-$name.service" --property=ActiveState --value)" = inactive || post_rc=2
  case "$(systemctl show "ar-local-$name.service" --property=UnitFileState --value)" in static|disabled) ;; *) post_rc=2;; esac
done
test ! -e /etc/ar-local || post_rc=2
if test "$rc" -ne 0; then printf 'HOLD real topology queue exit=%s post=%s\n' "$rc" "$post_rc"; exit "$rc"; fi
test "$post_rc" = 0
echo 'PASS_ACTUAL_NATIVE_TOPOLOGY_AND_LEASE_CLOSURE_ONLY; actual capture/state copy/dashboard active/financial worker inode proof NOT_ASSESSED_NO_GENUINE_INPUT'
