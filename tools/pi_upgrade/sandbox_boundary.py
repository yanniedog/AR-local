"""Actual worker-side Linux scope checks; no candidate imports before these pass."""
from __future__ import annotations
import os,re,sys
from pathlib import Path

def require_worker_scope(*readonly_paths):
    if sys.platform!='linux' or os.geteuid()==0 or not sys.flags.isolated or not sys.flags.dont_write_bytecode:
        raise ValueError('native ordinary isolated Python worker required')
    status=dict(line.split(':',1) for line in Path('/proc/self/status').read_text().splitlines() if ':' in line)
    if status.get('NoNewPrivs','').strip()!='1' or any(status.get(k,'').strip()!='0000000000000000' for k in ('CapInh','CapPrm','CapEff','CapBnd','CapAmb')) or status.get('Groups','').strip():
        raise ValueError('worker privilege scope differs')
    parent=os.environ.get('AR_REHEARSAL_PARENT_NET','')
    current=os.readlink('/proc/self/ns/net')
    if not re.fullmatch(r'net:\[\d+\]',parent) or parent==current:
        raise ValueError('worker network namespace not independently distinct')
    interfaces={line.split(':',1)[0].strip() for line in Path('/proc/net/dev').read_text().splitlines()[2:] if ':' in line}
    if interfaces!={'lo'} or len(Path('/proc/net/route').read_text().splitlines())!=1:
        raise ValueError('worker has an unexpected interface or route')
    for p in readonly_paths:
        p=Path(p)
        if p.resolve()!=p or not p.exists() or not os.statvfs(p).f_flag&os.ST_RDONLY:
            raise ValueError('worker input not canonical actual read-only mount')
    if os.environ.get('HOME')!='/nonexistent' or Path('/etc/sudoers').exists() or Path('/home').exists() or Path('/root').exists():
        raise ValueError('worker credential paths are exposed')
