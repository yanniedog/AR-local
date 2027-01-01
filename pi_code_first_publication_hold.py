"""Code-first producer publication quarantine; no release permit in this revision.

The durable owner marker is required for activation, but its absence cannot
permit egress: every reviewed writer on the actual Pi is fail closed. A later
separately approved and protected change must commission a real one-shot
publication permit and reader-controlled release. No environment override.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import subprocess
import selectors
import time
from pathlib import Path

PI_ROOT = Path('/srv/ar-local')
HOLD_FILE = PI_ROOT / 'data/state/code-first-publication-hold.json'
OWNER_SHA = 'a60da795fcfe52d74e30c1a2b2249a1aab0dc4e009e0d8a977b00b606b00104f'
BASE = 'ee228406164b228ab1b0512c70228d6a62af6ba3'
PREVIOUS = '868b2e56075426c59add6ce45184605ae78d96bf'


def code_first(plan):
    return plan.get('owner_scope_authorization', {}).get('sha256') == OWNER_SHA


def _unique(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError('duplicate publication hold field')
        value[key] = item
    return value


# Exact continuation of the real 1 January code-first qualification. This is
# not a general control-state waiver; the original canary and reader stay intact.
CONTINUATION_QUALIFIED = 'c7200548a7cff1043228942975743068bd40ea89'
_CONT_ORIGINAL_SHA = '3872c5abb59246b0c7f914214a5f0f06611709e3e834644be3733564ddec292a'
_CONT_CANARY_SHA = '1bfb8b6d9b48ad71c1a0e6b5a05851808414d56266618778611c8f8397bbc7cb'
_CONT_QUEUE_SHA = 'a0f21d075d68ec31edc7aecb4d65dbcec6b79b144eb32a5cef9b09e41c878196'
_CONT_APP_SHA = 'd83cf668d3679f8225bedeaf49f7775a98e90438e3baa193d138ba50713c78b9'
_CONT_HOLD_SHA = '2eca554e5933e6e721e0213a2109e78f4ab713873a703d58e163cdb7e3a3ca17'
_CONT_RETRY = 'app-payload-retries/95049bed04d096182d591fc5118a0da9c7609c33e68f7eba5ba78c69b7df16e3.json'
_CONT_BEFORE = {'bytes':380,'sha256':'cc9c84a867198d54ccdaff00dd15d7a5e219bdd95310f478f40cfb4792cdd965'}
_CONT_AFTER = {'bytes':380,'sha256':'333d3ed99c16c5d963c9e822c77cf8e225a36d2695a04c8974a3a799f87f54cb'}
_CONT_JOURNAL = {'invocation_id':'ef98feacb8774a39929214f8ae7016e2','bytes':6409,
                 'sha256':'e1268ce1feae4697aff95744b9a6d31760f3dae94b3cf2b37a36cc9ca7f26e98'}
_SMOKE_PRIOR_TARGET = '5a4e061380734d0b48b9b7521cfbc572ff329b63'
_SMOKE_PRIOR_CONTINUATION = '8a6119e331767a713dd2e61a2a989ebf643ee69ef5e1c94a29f9fc1ddd568c34'
_SMOKE_PRIOR_RESULT = '815162f44f61922293c0b3e73c8960331b615eca49b6590b8a5ef6eb96814220'
_SMOKE_PRIOR_RELEASE = '28b1bf777296ea76108a0328c167d352173e22130b03bcb624c6d5126d02b50b'
_SMOKE_PRIOR_FAILURE = 'efe87e6ff8f863523d5d70cd923dcfbf870ea0929dbe7780550c6a86d6f4f86c'
_SMOKE_STAGE_TARGET = '45e162aa96735cdbc00a931448c685f6d8877121'
_LEASE_STAGE_TARGET = 'aabaf83e4fad5b338b751b7fe3baf64028af014e'
_RESOURCE_STAGE_TARGET = '67dde10275c15b5a6c8f127399dc909713b12c3c'
_RESOURCE_PRIOR_LEASE = '4cfccc989e31b3e3e27d7e7e9a5f1faca1206ed042720de5220b5b3c0f05ae29'
_RESOURCE_PRIOR_PLAN = '5e87512d685d409a564e6ca003e7e975d95ca89a4b9c1b8489548f3ca8f7333c'
_RESOURCE_PRIOR_MANIFEST = '2f8861d97d4040fd5380b00c1ee3f3036681132e44c5ab5d3d98a6281b09fa6f'
_RESOURCE_PRIOR_RESULT = '3649f3e47ab5cbe8d9b0d0b771ac990ff65f10f705935ecd3e8c5d672fdd094e'
_RESOURCE_PRIOR_RELEASE = '5fab6874541d3645829007ba9b06967b7519560af88abfb1a6caf04825323600'
_RESOURCE_PRIOR_FAILURE = '5a98c209c71a7a6b807c33304dfae3ad40ddd9bc6df383f16a7b27d938393eeb'
_RESOURCE_PRIOR_READY = '4439972e8f08b1ce109c915878b428fa9e72d7d4943c3468c1965f886882269d'
_RESOURCE_PRIOR_VERIFY = '31615fae3664e3f3fa5ff30b933e467904738fbedbafbf04d4eb12bc02086a31'
_LEASE_PRIOR_SMOKE = 'a4acec5156d516c1c193696947942a1a1cbd306d737e94169f987e91155b412c'
_LEASE_PRIOR_PLAN = '01d6ede22475b8d6b7019e41f05ea9869f8a9ae9241c4885d94c1a051dc098b8'
_LEASE_PRIOR_MANIFEST = '053f8212c37ee168e3d1a420175203dc32b5316bc52b954b497f7ac67adef9e2'
_LEASE_ATTEMPTS = (
    ('ar-local-queue-task-25260cf737b2411599f79f62ad9df8a6','269cf2bcb999cb3b737f04ae97d7b12d0d15d59c5cd6664dbfc6c126afccc95f',
     'local-service-1798778197277572346.txt','9277701ecc75ad6e39ebff4a67f287da92bc8a4b14c75e6966e77f5761139454',
     'ad7bd1fc76a64c7897fdb4b8249c23dc','c2ac4250950344ea9506fd32d7b1eae4'),
    ('ar-local-queue-task-3bda9f75cb1c4fe4b6b2bd1db2c70212','3d04f23be1f2c8d64cd966b981856ee3041165385165fb05b5c728fb8515d97e',
     'local-service-1798778283982711484.txt','2ab4f1ec136a4eb2345ad8084ce1763bd7ec4ef420fab8de76b2f0b976ed0a59',
     'a5d85ddf042c44519812fe2f16006fdc','2765b77c993f4a098f86e83c31f2dbad'))

_SMOKE_TIMEOUT_RETRY = 'app-payload-retries/7d3914a7d41e291a27d96d512803bded5f8c74edde82d5ab1df22f4f1d5e6405.json'
_SMOKE_TIMEOUT_BEFORE = {'bytes':381,'sha256':'e305a0628b2d8db7a733dd032565785fc500e1326a42c95e36606f20708afb58'}
_SMOKE_TIMEOUT_AFTER = {'bytes':381,'sha256':'22676e0a34aa850b06fba9bfedfeb766b9f0bd5c2cd447dcddb122b0709f436a'}
_SMOKE_TIMEOUT_JOURNAL = {'invocation_id':'f845dd2524404303b409a3b0b8307f5b','bytes':4505,
                          'sha256':'b67f9a558cb4d30dd778e6bddb03e85dea7e9a064faaf234a0ded7a92a36257d'}

_CONT_PATHS = {'pi_cdr_quality_local_upgrade.py','pi_code_first_publication_hold.py',
               'scripts/lib/pr-product-ci-policy.mjs','.github/workflows/arm64-pi-upgrade-rehearsal.yml'}


def _need(value, message):
    if not value:
        raise ValueError(message)


def qualification_plan(plan):
    """Return the original exact qualified plan only for this sealed continuation."""
    ref = plan.get('code_first_continuation')
    if ref is None:
        _need(plan.get('code_first_smoke_retry') is None and plan.get('code_first_lease_retry') is None and plan.get('code_first_resource_retry') is None and plan.get('code_first_numa_retry') is None,'second retry requires original exact continuation')
        return plan
    from pi_cdr_quality_local_checkout import private_read
    root = Path(plan['operation_root']).parent
    _need(root.is_absolute() and root.resolve()==root and root.stat().st_uid==os.geteuid() and not root.stat().st_mode&0o077,
          'exact private continuation operation parent differs')
    path = root / 'evidence/code-first-control-continuation.json'
    original_path = root / ('local-upgrade-'+_CONT_ORIGINAL_SHA+'.json')
    _need(code_first(plan) and isinstance(ref,dict) and set(ref)=={'path','sha256'} and ref['path']==str(path)
          and re.fullmatch('[0-9a-f]{64}',ref['sha256']) and path.resolve()==path
          and path.stat().st_uid==os.geteuid() and not path.stat().st_mode&0o077,'exact private continuation reference differs')
    old = private_read(original_path,_CONT_ORIGINAL_SHA)
    target = plan.get('target_commit','')
    retry = plan.get('code_first_smoke_retry'); lease_retry=plan.get('code_first_lease_retry'); resource_retry=plan.get('code_first_resource_retry'); numa_retry=plan.get('code_first_numa_retry')
    _need((lease_retry is None or retry is not None) and (resource_retry is None or lease_retry is not None) and (numa_retry is None or resource_retry is not None),'retry requires original exact antecedent receipt')
    prior_target = _SMOKE_PRIOR_TARGET if retry is not None else target
    _need(re.fullmatch('[0-9a-f]{40}',target) and target!=CONTINUATION_QUALIFIED
          and old['target_commit']==CONTINUATION_QUALIFIED and old['app']['sha256']==_CONT_APP_SHA
          and old['publication_hold']['sha256']==_CONT_HOLD_SHA,'exact original code-first receipt differs')
    expected = {'schema':'ar-local-code-first-control-continuation-v1','qualified_target':CONTINUATION_QUALIFIED,
                'successor_target':prior_target,'original_plan':{'path':str(original_path),'sha256':_CONT_ORIGINAL_SHA},
                'original_canary':{'path':str(root/'operation/canary.json'),'sha256':_CONT_CANARY_SHA},
                'original_queue':{'path':str(root/'operation/canary-queue.json'),'sha256':_CONT_QUEUE_SHA},
                'original_app':old['app'],'publication_hold':old['publication_hold'],
                'retry_delta':{'path':_CONT_RETRY,'before':_CONT_BEFORE,'after':_CONT_AFTER,'journal':_CONT_JOURNAL}}
    _need(private_read(path,ref['sha256'])==expected,'actual narrow continuation receipt differs')
    allowed={'schema','target_commit','source_root','ci','dispositions'}
    source_name='continuation-producer'
    if retry is not None:
        _need(ref['sha256']==_SMOKE_PRIOR_CONTINUATION and target!=_SMOKE_PRIOR_TARGET,
              'second attempt must bind the exact prior continuation and a new target')
        smoke_plan={**plan,'target_commit':_LEASE_STAGE_TARGET,'operation_root':str(root/'operation-retry2')} if lease_retry is not None else plan
        validate_smoke_retry(smoke_plan, root, retry)
        allowed.add('operation_root')
        source_name='continuation-producer-retry2'
        if lease_retry is not None:
            lease_plan={**plan,'target_commit':_RESOURCE_STAGE_TARGET,'operation_root':str(root/'operation-retry3')} if resource_retry is not None else plan
            validate_lease_retry(lease_plan,root,lease_retry)
            source_name='continuation-producer-retry3'
            if resource_retry is not None:
                resource_plan={**plan,'target_commit':_NUMA_STAGE_TARGET,'operation_root':str(root/'operation-retry4')} if numa_retry is not None else plan
                validate_resource_retry(resource_plan,root,resource_retry)
                source_name='continuation-producer-retry4'
                if numa_retry is not None:
                    validate_numa_retry(plan,root,numa_retry)
                    source_name='continuation-producer-retry5'
    _need(plan.get('schema') in ('ar-local-owner-local-upgrade-v1','ar-local-owner-local-activation-v1')
          and all(plan.get(k)==v for k,v in old.items() if k not in allowed)
          and plan['source_root']==str(root/source_name)
          and plan['dispositions']=={'path':str(root/source_name/'docs/evidence/cdr-quality-20260912/historical-dispositions.json'),
                                    'sha256':old['dispositions']['sha256']},'continuation changes original owner/qualification scope')
    return old


def validate_smoke_retry(plan, root, retry):
    from pi_cdr_quality_local_checkout import private_read
    path=root/'evidence/code-first-smoke-retry.json'
    work=root/'operation/transaction'
    result=work/'result.json'
    release=work/'manual-release-6cab261d80214fe1a6a39246f86f14ca.json'
    failure=work/'forward-failure-b882902719144de8b36e6f94e84b3a35.json'
    _need(isinstance(retry,dict) and set(retry)=={'path','sha256'} and retry['path']==str(path)
          and re.fullmatch('[0-9a-f]{64}',retry['sha256']) and plan['operation_root']==str(root/'operation-retry2'),
          'second attempt requires a distinct exact private operation and receipt')
    expected={'schema':'ar-local-code-first-smoke-retry-v1','previous_target':_SMOKE_PRIOR_TARGET,
              'successor_target':plan['target_commit'],'prior_continuation':plan['code_first_continuation'],
              'prior_result':{'path':str(result),'sha256':_SMOKE_PRIOR_RESULT},
              'prior_release':{'path':str(release),'sha256':_SMOKE_PRIOR_RELEASE},
              'prior_failure':{'path':str(failure),'sha256':_SMOKE_PRIOR_FAILURE},
              'operation_root':plan['operation_root']}
    _need(private_read(path,retry['sha256'])==expected,'actual second-attempt authorization binding differs')
    actual=private_read(result,_SMOKE_PRIOR_RESULT); released=private_read(release,_SMOKE_PRIOR_RELEASE)
    stopped=private_read(failure,_SMOKE_PRIOR_FAILURE)
    _need(actual.get('result')=='RECOVERED' and actual.get('execution_status')=='ROLLED_BACK'
          and actual.get('target_commit')==PREVIOUS and actual.get('candidate_code_sha')==_SMOKE_PRIOR_TARGET
          and actual.get('site_commit')==plan['site_previous_commit'] and actual.get('daily_timer_state')=='active'
          and actual.get('retained_public_head',{}).get('status')=='VERIFIED_RETAINED_PUBLIC_HEAD'
          and actual.get('protected_data')=='UNCHANGED' and actual.get('publication_status')=='PREDECESSOR_RESTORED_OLD_CODE_NOT_QUARANTINED'
          and released.get('terminal_sha256')==_SMOKE_PRIOR_RESULT and not (work/'switch-intent.json').exists()
          and stopped.get('phase')=='pre-switch-smoke' and stopped.get('message')=='unexpected actual code-root state',
          'exact prior no-switch recovery receipt differs')
    return actual


def lease_attempt_refs(root):
    old=root/'operation-retry2'
    return [{'queue':{'path':str(old/('queue-attempt-'+unit+'.json')),'sha256':qsha},
             'service':{'path':str(old/log),'sha256':lsha}} for unit,qsha,log,lsha,_,_ in _LEASE_ATTEMPTS]


def validate_lease_retry(plan,root,lease_retry):
    from pi_cdr_quality_local_checkout import private_read
    from pi_cdr_quality_digest import read_digest
    path=root/'evidence/code-first-lease-retry.json';prior=root/'operation-retry2'
    old_plan=root/('local-upgrade-'+_LEASE_PRIOR_PLAN+'.json')
    old_manifest=prior/('local-activation-'+_LEASE_PRIOR_MANIFEST+'.json')
    smoke=plan['code_first_smoke_retry']
    _need(isinstance(lease_retry,dict) and set(lease_retry)=={'path','sha256'} and lease_retry['path']==str(path)
          and re.fullmatch('[0-9a-f]{64}',lease_retry['sha256']) and smoke['sha256']==_LEASE_PRIOR_SMOKE
          and plan['target_commit']!=_LEASE_STAGE_TARGET and plan['operation_root']==str(root/'operation-retry3')
          and prior.resolve()==prior and not (prior/'transaction').exists(),'exact no-intent lease retry scope differs')
    expected={'schema':'ar-local-code-first-lease-retry-v1','previous_target':_LEASE_STAGE_TARGET,
              'successor_target':plan['target_commit'],'prior_smoke_retry':smoke,
              'prior_plan':{'path':str(old_plan),'sha256':_LEASE_PRIOR_PLAN},
              'prior_manifest':{'path':str(old_manifest),'sha256':_LEASE_PRIOR_MANIFEST},
              'failed_attempts':lease_attempt_refs(root),'operation_root':plan['operation_root']}
    _need(private_read(path,lease_retry['sha256'])==expected,'exact second no-intent attempt receipt differs')
    original=private_read(old_plan,_LEASE_PRIOR_PLAN)
    _need(original['target_commit']==_LEASE_STAGE_TARGET and original['operation_root']==str(prior)
          and original['code_first_smoke_retry']==smoke,'actual prior failed sealed plan differs')
    d,_=read_digest(old_manifest,root=root,capture=False,max_bytes=4*1024**2)
    info=old_manifest.lstat();_need(d.sha256==_LEASE_PRIOR_MANIFEST and d.size==3278133 and info.st_uid==os.geteuid() and info.st_nlink==1 and stat.S_IMODE(info.st_mode)==0o400,'actual previous sealed activation differs')
    units=[]
    for unit,qsha,log,lsha,job,inv in _LEASE_ATTEMPTS:
        q=private_read(prior/('queue-attempt-'+unit+'.json'),qsha); binding=q['binding']
        _need(q.get('schema')=='ar-local-owner-queue-attempt-v1' and q.get('action')=='upgrade-local-worker'
              and q.get('manifest_sha256')==_LEASE_PRIOR_MANIFEST and binding.get('unit')==unit+'.service'
              and binding.get('job_id')==job and binding.get('invocation_id')==inv and binding.get('max_runtime')==2700,
              'actual prior failed native admission differs')
        d,raw=read_digest(prior/log,root=root,capture=True,max_bytes=1024)
        _need(d.sha256==lsha and d.size==593 and raw.count(b'actual original stock recovery and owned manual lease closure unavailable')==1
              and raw.count(b'Finished with result: exit-code')==1 and raw.count(job.encode())==1,
              'actual prior no-intent native failure differs')
        units.append(binding['unit'])
    return units


def resource_prior_refs(root):
    prior=root/'operation-retry3';work=prior/'transaction'
    smoke=work/'rollback-smoke-4a9167f2a23b449d92fafb62e1a5a7e9/smoke'
    return {'prior_plan':{'path':str(root/('local-upgrade-'+_RESOURCE_PRIOR_PLAN+'.json')),'sha256':_RESOURCE_PRIOR_PLAN},
            'prior_manifest':{'path':str(prior/('local-activation-'+_RESOURCE_PRIOR_MANIFEST+'.json')),'sha256':_RESOURCE_PRIOR_MANIFEST},
            'prior_result':{'path':str(work/'result.json'),'sha256':_RESOURCE_PRIOR_RESULT},
            'prior_release':{'path':str(work/'manual-release-4a9167f2a23b449d92fafb62e1a5a7e9.json'),'sha256':_RESOURCE_PRIOR_RELEASE},
            'prior_failure':{'path':str(work/'forward-failure-a57cce37c9384969baf2ccfa5176e10d.json'),'sha256':_RESOURCE_PRIOR_FAILURE},
            'rollback_readiness':{'path':str(smoke/'rollback-readiness.json'),'sha256':_RESOURCE_PRIOR_READY},
            'rollback_verify_local':{'path':str(smoke/'rollback-verify-local.json'),'sha256':_RESOURCE_PRIOR_VERIFY}}


def validate_resource_retry(plan,root,resource_retry):
    from pi_cdr_quality_local_checkout import private_read
    from pi_cdr_quality_digest import read_digest
    path=root/'evidence/code-first-resource-retry.json';prior=root/'operation-retry3';work=prior/'transaction'
    refs=resource_prior_refs(root);lease=plan['code_first_lease_retry']
    _need(isinstance(resource_retry,dict) and set(resource_retry)=={'path','sha256'} and resource_retry['path']==str(path)
          and re.fullmatch('[0-9a-f]{64}',resource_retry['sha256']) and lease['sha256']==_RESOURCE_PRIOR_LEASE
          and plan['target_commit']!=_RESOURCE_STAGE_TARGET and plan['operation_root']==str(root/'operation-retry4'),
          'exact resource recovery successor scope differs')
    expected={'schema':'ar-local-code-first-resource-retry-v1','previous_target':_RESOURCE_STAGE_TARGET,
              'successor_target':plan['target_commit'],'prior_lease_retry':lease,
              **refs,'operation_root':plan['operation_root']}
    _need(private_read(path,resource_retry['sha256'])==expected,'exact resource recovery continuation receipt differs')
    def read(name):return private_read(Path(refs[name]['path']),refs[name]['sha256'])
    original=read('prior_plan');actual=read('prior_result');release=read('prior_release');failure=read('prior_failure')
    manifest=Path(refs['prior_manifest']['path']);d,_=read_digest(manifest,root=root,capture=False,max_bytes=4*1024**2)
    info=manifest.lstat()
    _need(d.sha256==_RESOURCE_PRIOR_MANIFEST and d.size==3278518 and info.st_uid==os.geteuid()
          and info.st_nlink==1 and stat.S_IMODE(info.st_mode)==0o400,'exact prior resource recovery sealed manifest differs')
    _need(original['target_commit']==_RESOURCE_STAGE_TARGET and original['operation_root']==str(prior)
          and original['code_first_lease_retry']==lease and (work/'switch-intent.json').is_file(),
          'actual previous resource attempt differs')
    _need(actual.get('result')=='RECOVERED' and actual.get('execution_status')=='ROLLED_BACK'
          and actual.get('target_commit')==PREVIOUS and actual.get('candidate_code_sha')==_RESOURCE_STAGE_TARGET
          and actual.get('site_commit')==plan['site_previous_commit'] and actual.get('daily_timer_state')=='active'
          and actual.get('protected_data')=='UNCHANGED' and actual.get('publication_status')=='PREDECESSOR_RESTORED_OLD_CODE_NOT_QUARANTINED'
          and actual.get('retained_public_head',{}).get('status')=='VERIFIED_RETAINED_PUBLIC_HEAD'
          and release.get('terminal_sha256')==_RESOURCE_PRIOR_RESULT
          and failure.get('phase')=='paired-switch' and failure.get('message')=='workload_swapped'
          and actual.get('queue',{}).get('unit')=='ar-local-queue-task-c4ecab3b265441e1958c946ba502d0f0.service',
          'actual resource recovery result or release differs')
    for name,phase in (('rollback_readiness','rollback-readiness'),('rollback_verify_local','rollback-verify-local')):
        v=read(name);_need(v.get('phase')==phase and v.get('result')=='PASS','actual prior rollback smoke absent')
    return actual


_NUMA_STAGE_TARGET = '29c88ad8041268c33cad4265e69c686d0d9aa49e'
_NUMA_PRIOR_RESOURCE = 'aca4aaffc0bda716eb1419a5fd145926380c50376701cb93287eb70a4c9ea3dc'
_NUMA_PRIOR_PLAN = '0899f2fb75717d397ed4c444eaef9e4e57844c15047503aa290afc6cddc7865a'
_NUMA_PRIOR_MANIFEST = '68c0270aefe9daad3f1ca740129b9010bfb6e8182cc9f7d86619155b0f5ccc59'
_NUMA_PRIOR_RESULT = '408c5eb750e2d403c5c6401faccc62fa38d3c4c5a4778d108af1f858dac62564'
_NUMA_PRIOR_RELEASE = '97dbe4332e8087a21043d97263c8e08f5cc171cc5fad33a6df122e5e2f0dd3e8'
_NUMA_PRIOR_FAILURE = '90417b7d2f9830d57f74ae23b0e2de7db1570a27a9b78f8799e27568ff4dc713'
_NUMA_PRIOR_DIAGNOSTIC = '29fc8ef78a56ee1f878b0bc03c6ef5d5469cc88843b4acc08d36e18a14e8749d'
_NUMA_OLDER_INTENT = '20fdca74c9513cee5b876ed63628642846a2cb02e2a55faeba44e2cde19c5e38'


def numa_prior_refs(root):
    prior=root/'operation-retry4';work=prior/'transaction'
    return {'prior_plan':{'path':str(root/('local-upgrade-'+_NUMA_PRIOR_PLAN+'.json')),'sha256':_NUMA_PRIOR_PLAN},
            'prior_manifest':{'path':str(prior/('local-activation-'+_NUMA_PRIOR_MANIFEST+'.json')),'sha256':_NUMA_PRIOR_MANIFEST},
            'prior_result':{'path':str(work/'result.json'),'sha256':_NUMA_PRIOR_RESULT},
            'prior_release':{'path':str(work/'manual-release-06fbf628d8364a86968d610ca3e0f381.json'),'sha256':_NUMA_PRIOR_RELEASE},
            'prior_failure':{'path':str(work/'forward-failure-134b12a711e44a20892bdf4d692244c7.json'),'sha256':_NUMA_PRIOR_FAILURE},
            'prior_diagnostic':{'path':str(work/'resource-admission-failure-1798782514272949347.json'),'sha256':_NUMA_PRIOR_DIAGNOSTIC},
            'older_switch_intent':{'path':str(root/'operation-retry3/transaction/switch-intent.json'),'sha256':_NUMA_OLDER_INTENT}}


def validate_numa_retry(plan,root,numa_retry):
    from pi_cdr_quality_local_checkout import private_read
    from pi_cdr_quality_digest import read_digest
    path=root/'evidence/code-first-numa-retry.json';prior=root/'operation-retry4';work=prior/'transaction'
    refs=numa_prior_refs(root);resource=plan['code_first_resource_retry']
    _need(isinstance(numa_retry,dict) and set(numa_retry)=={'path','sha256'} and numa_retry['path']==str(path)
          and re.fullmatch('[0-9a-f]{64}',numa_retry['sha256']) and resource['sha256']==_NUMA_PRIOR_RESOURCE
          and plan['target_commit']!=_NUMA_STAGE_TARGET and plan['operation_root']==str(root/'operation-retry5'),
          'exact NUMA recovery successor scope differs')
    expected={'schema':'ar-local-code-first-numa-retry-v1','previous_target':_NUMA_STAGE_TARGET,
              'successor_target':plan['target_commit'],'prior_resource_retry':resource,**refs,'operation_root':plan['operation_root']}
    _need(private_read(path,numa_retry['sha256'])==expected,'exact NUMA recovery continuation receipt differs')
    def read(name,size):
        p=Path(refs[name]['path']);d,b=read_digest(p,root=root,capture=True,max_bytes=size);s=p.lstat()
        _need(d.sha256==refs[name]['sha256'] and d.size==size and s.st_uid==os.geteuid() and s.st_nlink==1 and stat.S_IMODE(s.st_mode)==0o400,'exact prior NUMA receipt custody differs')
        return json.loads(b,object_pairs_hook=_unique)
    original=read('prior_plan',3059);actual=read('prior_result',7053);release=read('prior_release',252);failure=read('prior_failure',134);diagnostic=read('prior_diagnostic',241)
    manifest=Path(refs['prior_manifest']['path']);d,_=read_digest(manifest,root=root,capture=False,max_bytes=4*1024**2);s=manifest.lstat()
    _need(d.sha256==_NUMA_PRIOR_MANIFEST and d.size==3278912 and s.st_uid==os.geteuid() and s.st_nlink==1 and stat.S_IMODE(s.st_mode)==0o400,'exact prior NUMA sealed manifest differs')
    intent=read('older_switch_intent',111);old=private_read(Path(resource_prior_refs(root)['prior_plan']['path']),_RESOURCE_PRIOR_PLAN)
    _need(intent=={'target':old['target_commit'],'site_target':old['site_target_commit']},'exact older switch intent differs')
    _need(original['target_commit']==_NUMA_STAGE_TARGET and original['operation_root']==str(prior)
          and original['code_first_resource_retry']==resource and not (work/'switch-intent.json').exists() and not (work/'switch-intent.json').is_symlink(),
          'actual previous no-switch resource attempt differs')
    _need(actual.get('result')=='RECOVERED' and actual.get('execution_status')=='ROLLED_BACK'
          and actual.get('target_commit')==PREVIOUS and actual.get('candidate_code_sha')==_NUMA_STAGE_TARGET
          and actual.get('site_commit')==plan['site_previous_commit'] and actual.get('daily_timer_state')=='active'
          and actual.get('protected_data')=='UNCHANGED' and actual.get('publication_status')=='PREDECESSOR_RESTORED_OLD_CODE_NOT_QUARANTINED'
          and actual.get('retained_public_head',{}).get('status')=='VERIFIED_RETAINED_PUBLIC_HEAD'
          and release.get('terminal_sha256')==_NUMA_PRIOR_RESULT
          and failure.get('phase')=='pre-native-resource-admission' and failure.get('message')=='workload_swapped'
          and diagnostic.get('result')=='BLOCKED' and diagnostic.get('reason')=='workload_swapped' and diagnostic.get('samples')==1
          and diagnostic.get('peak_swap_bytes')==11304960 and diagnostic.get('peak_rss_bytes')==112508928
          and actual.get('queue',{}).get('unit')=='ar-local-queue-task-92e4af78bbf14c26852acf5ba59a7f4c.service',
          'actual previous no-switch NUMA recovery result differs')
    return actual


def require_numa_unit(manifest,binding):
    # Forward only: an inverse must never be blocked by this extra admission.
    if manifest.get('code_first_numa_retry') is None:return
    import ctypes,platform
    from pi_cdr_quality_digest import read_digest
    installed=Path('/usr/local/lib/shared-pi-queue/pi_shared_task.py');source=Path(manifest['source_root'])/'pi_shared_task.py'
    d,_=read_digest(installed,root=installed.parent,capture=False,max_bytes=65536);s=installed.lstat()
    _need(s.st_uid==0 and s.st_nlink==1 and stat.S_IMODE(s.st_mode)==0o644 and d.sha256==hashlib.sha256(source.read_bytes()).hexdigest(),'actual reviewed root-owned NUMA launcher differs')
    _need(platform.machine()=='aarch64' and Path('/sys/devices/system/node/online').read_text().strip()=='0-7' and binding['max_runtime']==2700,'actual NUMA topology/admission differs')
    values=dict(line.split('=',1) for line in subprocess.check_output(['/usr/bin/systemctl','show',binding['unit'],'-p','NUMAPolicy','-p','NUMAMask'],text=True,timeout=10).splitlines())
    _need(values=={'NUMAPolicy':'interleave','NUMAMask':'0-7'},'actual admitting systemd NUMA policy differs')
    c=ctypes.CDLL(None,use_errno=True);c.syscall.restype=ctypes.c_long;mode=ctypes.c_int(-1);mask=ctypes.c_ulong(0)
    _need(c.syscall(236,ctypes.byref(mode),ctypes.byref(mask),ctypes.c_ulong(64),ctypes.c_void_p(0),ctypes.c_ulong(0))==0 and mode.value==3 and mask.value==0xff,'actual worker NUMA policy differs')
    for pid in (binding['owner_pid'],os.getpid()):
        status=dict(line.split(':',1) for line in Path('/proc',str(pid),'status').read_text().splitlines() if ':' in line)
        maps=Path('/proc',str(pid),'numa_maps').read_text().splitlines()
        _need(status.get('Mems_allowed_list','').strip()=='0-7' and maps and all(len(line.split())>1 and line.split()[1]=='interleave:0-7' for line in maps),'actual queue owner/worker NUMA allocation policy differs')


def record_native_start_failure(work,monitor,error):
    # Record actual available aggregate sampler diagnostics; never imply a
    # successful sample or interfere with ordinary failure recovery.
    try:
        from pi_cdr_quality_local_checkout import private_write
        private_write(work/('resource-admission-failure-'+str(time.time_ns())+'.json'),
                      {'schema':'ar-local-native-resource-admission-failure-v1','result':'BLOCKED',
                       'type':type(error).__name__,'reason':str(error)[:256],
                       'samples':monitor.samples,'peak_rss_bytes':monitor.peak_rss,
                       'peak_swap_bytes':monitor.peak_swap,'max_sample_gap_seconds':monitor.max_gap})
    except (OSError,ValueError,RuntimeError):
        pass


def qualification_operation(plan):
    return Path(qualification_plan(plan)['operation_root'])


def require_prior_smoke_recovery(plan, terminal_admission, native_terminal):
    if plan.get('code_first_smoke_retry') is not None:
        root=Path(plan['operation_root']).parent
        prior=plan.get('code_first_lease_retry')
        smoke_plan={**plan,'target_commit':_LEASE_STAGE_TARGET,'operation_root':str(root/'operation-retry2')} if prior is not None else plan
        actual=validate_smoke_retry(smoke_plan,root,plan['code_first_smoke_retry'])
        if prior is not None:
            from pi_cdr_quality_local_checkout import private_read
            extra=plan.get('code_first_resource_retry')
            lease_plan={**plan,'target_commit':_RESOURCE_STAGE_TARGET,'operation_root':str(root/'operation-retry3')} if extra is not None else plan
            units=validate_lease_retry(lease_plan,root,prior)
            for unit in units:native_terminal(unit)
            queue=private_read(Path('/var/lib/shared-pi-queue/state.json'))
            _need(isinstance(queue.get('jobs'),list) and not any(j.get('unit') in units for j in queue['jobs']),
                  'actual prior failed native queue remains active')
            if extra is not None:
                numa=plan.get('code_first_numa_retry'); resource_plan={**plan,'target_commit':_NUMA_STAGE_TARGET,'operation_root':str(root/'operation-retry4')} if numa is not None else plan
                recovered=validate_resource_retry(resource_plan,root,extra)
                _need(terminal_admission(root/'operation-retry3/transaction',recovered['queue']['unit'])==recovered,
                      'actual additional resource recovery native/manual closure unavailable')
                if numa is not None:
                    recovered=validate_numa_retry(plan,root,numa)
                    _need(terminal_admission(root/'operation-retry4/transaction',recovered['queue']['unit'])==recovered,'actual prior no-switch NUMA recovery native/manual closure unavailable')
        _need(terminal_admission(root/'operation/transaction',actual['queue']['unit'])==actual,
              'actual original stock recovery and owned manual lease closure unavailable')


def macro_durable_snapshot(directory, names):
    result={}
    for name in sorted(names):
        path=directory/name
        fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC|os.O_NONBLOCK)
        try:
            a=os.fstat(fd)
            shape=lambda x:(x.st_dev,x.st_ino,x.st_size,x.st_mtime_ns,x.st_mode,x.st_uid,x.st_nlink)
            _need(path.resolve()==path and stat.S_ISREG(a.st_mode) and a.st_nlink==1
                  and a.st_uid==os.geteuid() and a.st_size<=16*1024**2,'actual macro state custody differs')
            digest=hashlib.sha256(); total=0
            while chunk:=os.read(fd,65536):
                total+=len(chunk); _need(total<=a.st_size,'macro state grew during read'); digest.update(chunk)
            _need(total==a.st_size and shape(a)==shape(os.fstat(fd))==shape(path.lstat()),'macro state changed during read')
            result[name]=list(shape(a)[:6])+[digest.hexdigest()]
        finally:
            os.close(fd)
    return result


def check_macro_read_sidecars(directory, names):
    # Called under the existing exclusive macro-writer lock. A live read-only
    # SQLite connection can create an empty WAL and one SHM index region.
    # It cannot commit data; nonempty WAL or unrelated state remains fatal.
    sidecars={'local-macro.sqlite-wal':0,'local-macro.sqlite-shm':32768}
    current={p.name for p in directory.iterdir()}
    base=names|{'pi-dashboard-dom.html'}
    _need(current in (base,base|set(sidecars)), 'unexpected actual code-root state')
    for name in current-base:
        path=directory/name
        fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC|os.O_NONBLOCK)
        try:
            a=os.fstat(fd); b=path.lstat()
            identity=lambda x:(x.st_dev,x.st_ino,x.st_mode,x.st_uid,x.st_nlink,x.st_size)
            _need(path.resolve()==path and stat.S_ISREG(a.st_mode) and a.st_uid==os.geteuid()
                  and a.st_nlink==1 and a.st_size==sidecars[name] and not a.st_mode&0o022
                  and identity(a)==identity(b)==identity(os.fstat(fd)),
                  'actual macro SQLite read sidecar custody or empty WAL differs')
        finally:
            os.close(fd)


def require_smoke_timeout_delta(data):
    # Exact second retained-source timeout; this is not a general retry waiver.
    # The terminal descriptor and private actual invocation evidence are both
    # bounded. No public write, cooldown change or reclassification occurs.
    from pi_cdr_quality_digest import read_digest
    path=data/'state'/_SMOKE_TIMEOUT_RETRY
    digest,raw=read_digest(path,root=data/'state',capture=True,max_bytes=4096)
    info=path.lstat()
    expected={'attempt_id':'a3535b78dca848da8be29597bd3a090d','attempts':4,'cooldown_seconds':21600,
              'finished_at':'2027-01-01T03:50:04.707665+00:00','next_attempt_at':'2027-01-01T09:50:04.707665+00:00',
              'reason':'TimeoutExpired','schema_version':1,'source_key':Path(_SMOKE_TIMEOUT_RETRY).stem,
              'started_at':'2027-01-01T03:20:04.673402+00:00','status':'failed'}
    _need(digest.size==_SMOKE_TIMEOUT_AFTER['bytes'] and digest.sha256==_SMOKE_TIMEOUT_AFTER['sha256']
          and path.resolve()==path and stat.S_ISREG(info.st_mode) and info.st_uid==os.geteuid()
          and info.st_nlink==1 and stat.S_IMODE(info.st_mode)==0o600
          and json.loads(raw,object_pairs_hook=_unique)==expected,'actual second terminal timeout descriptor differs')
    invocation=_SMOKE_TIMEOUT_JOURNAL['invocation_id']
    proc=subprocess.Popen(['/usr/bin/journalctl','--no-pager','-o','cat','_SYSTEMD_INVOCATION_ID='+invocation],
                          stdout=subprocess.PIPE,stderr=subprocess.PIPE)
    poll=selectors.DefaultSelector(); buffers={'stdout':bytearray(),'stderr':bytearray()}
    caps={'stdout':_SMOKE_TIMEOUT_JOURNAL['bytes']+1,'stderr':1024};end=time.monotonic()+10
    try:
        for name,stream in (('stdout',proc.stdout),('stderr',proc.stderr)):
            os.set_blocking(stream.fileno(),False);poll.register(stream,selectors.EVENT_READ,name)
        while poll.get_map():
            remaining=end-time.monotonic();_need(remaining>0,'second terminal journal timeout')
            events=poll.select(remaining);_need(bool(events),'second terminal journal timeout')
            for key,_ in events:
                name=key.data;buf=buffers[name];chunk=os.read(key.fileobj.fileno(),max(1,caps[name]+1-len(buf)))
                if not chunk:poll.unregister(key.fileobj);continue
                buf.extend(chunk);_need(len(buf)<=caps[name],'second terminal journal exceeded bounded bytes')
        rc=proc.wait(timeout=max(.1,end-time.monotonic()))
    finally:
        poll.close();proc.stdout.close();proc.stderr.close()
        if proc.poll() is None:proc.kill();proc.wait(timeout=2)
    journal=bytes(buffers['stdout'])
    markers=(b'"job_id": "cfe657173bc14aa988fde56293508a28"',b'bank-rate history completed=227/227',
             b'"publication_retry": "blocked_TimeoutExpired"')
    _need(rc==0 and not buffers['stderr'] and len(journal)==_SMOKE_TIMEOUT_JOURNAL['bytes']
          and hashlib.sha256(journal).hexdigest()==_SMOKE_TIMEOUT_JOURNAL['sha256']
          and all(journal.count(x)==1 for x in markers) and journal.count(b'run_date=2026-12-31')==3
          and b'publish finished' not in journal and b'new_assets=' not in journal,
          'actual separate terminal timeout journal differs')


def continuation_state(plan, source, operation, canary):
    """Derive current source/control bindings without rewriting the original canary."""
    import pi_cdr_quality_activate as D
    from pi_cdr_quality_runtime_state import control_state
    old = qualification_plan(plan)
    files = D.source_files(source)
    numa=plan.get('code_first_numa_retry'); continuation_paths=_CONT_PATHS|({'pi_shared_task.py'} if numa is not None else set())
    if plan.get('code_first_smoke_retry') is not None:
        D.git(source,'merge-base','--is-ancestor',_SMOKE_STAGE_TARGET,plan['target_commit'])
        allowed={'pi_code_first_publication_hold.py','scripts/lib/pr-product-ci-policy.mjs','.github/workflows/arm64-pi-upgrade-rehearsal.yml'}
        if plan.get('code_first_lease_retry') is not None:
            D.git(source,'merge-base','--is-ancestor',_LEASE_STAGE_TARGET,plan['target_commit'])
            allowed.add('pi_cdr_quality_local_upgrade.py')
            if numa is not None:allowed.add('pi_shared_task.py')
            _need(set(D.git(source,'diff','--name-only',_LEASE_STAGE_TARGET,plan['target_commit']).splitlines())==allowed,
                  'lease-owner successor extends beyond exact reviewed controller/hold/policy/workflow')
            if plan.get('code_first_resource_retry') is not None:
                D.git(source,'merge-base','--is-ancestor',_RESOURCE_STAGE_TARGET,plan['target_commit'])
                _need(set(D.git(source,'diff','--name-only',_RESOURCE_STAGE_TARGET,plan['target_commit']).splitlines())==allowed,
                      'resource successor extends beyond exact reviewed controller/hold/policy/workflow')
                if numa is not None:
                    D.git(source,'merge-base','--is-ancestor',_NUMA_STAGE_TARGET,plan['target_commit'])
                    _need(set(D.git(source,'diff','--name-only',_NUMA_STAGE_TARGET,plan['target_commit']).splitlines())==allowed,'NUMA successor extends beyond exact reviewed launcher/controller/hold/policy/workflow')
        _need(set(D.git(source,'diff','--name-only',_SMOKE_STAGE_TARGET,plan['target_commit']).splitlines())==allowed,
              'second timeout successor extends beyond exact hold, policy and workflow trigger')
        D.git(source,'merge-base','--is-ancestor',_SMOKE_PRIOR_TARGET,plan['target_commit'])
        _need(set(D.git(source,'diff','--name-only',_SMOKE_PRIOR_TARGET,plan['target_commit']).splitlines())==continuation_paths,
              'second attempt changes beyond exact reviewed controller/hold/policy/workflow')
    if old is plan:
        _need(files==canary['source_files'],'actual source/protected observation changed')
        return files,canary['publication_controls']
    old_source=Path(old['source_root'])
    _need(D.sha(operation/'canary.json')==_CONT_CANARY_SHA and D.sha(operation/'canary-queue.json')==_CONT_QUEUE_SHA
          and D.clean_commit(old_source)==CONTINUATION_QUALIFIED and D.git(old_source,'rev-parse','HEAD^{tree}')=='d04d9c940b3da866fd8e2565bebe734d3ccfecf4'
          and D.source_files(old_source)==canary['source_files'],'original genuine qualification/source changed')
    D.git(source,'merge-base','--is-ancestor',CONTINUATION_QUALIFIED,plan['target_commit'])
    changed={k for k in set(files)|set(canary['source_files']) if files.get(k)!=canary['source_files'].get(k)}
    _need(changed==continuation_paths and set(D.git(source,'diff','--name-only',CONTINUATION_QUALIFIED,plan['target_commit']).splitlines())==continuation_paths,
          'continuation changes qualified audit/builder/product source')
    controls={**canary['publication_controls'],'files':dict(canary['publication_controls']['files'])}
    _need(controls['files'].get(_CONT_RETRY)==_CONT_BEFORE and canary['rollback_contract']['queue_compatible'] is True,
          'original exact retry/rollback boundary differs')
    controls['files'][_CONT_RETRY]=_CONT_AFTER
    data=PI_ROOT/'data'
    if plan.get('code_first_smoke_retry') is not None:
        _need(controls['files'].get(_SMOKE_TIMEOUT_RETRY)==_SMOKE_TIMEOUT_BEFORE,'original second retry control differs')
        controls['files'][_SMOKE_TIMEOUT_RETRY]=_SMOKE_TIMEOUT_AFTER
        require_smoke_timeout_delta(data)
    _need(control_state(data)==controls,'current controls differ beyond exact terminal sidecar retry delta')
    from pi_cdr_quality_digest import _identity, read_digest
    retry_path=data/'state'/_CONT_RETRY
    retry_digest,retry=read_digest(retry_path,root=data/'state',capture=True,max_bytes=_CONT_AFTER['bytes'])
    info=retry_path.lstat()
    # Bind the owner observation to the exact descriptor-verified identity.
    _need(_identity(info)==retry_digest.identity,
          'terminal retry custody differs from verified descriptor identity')
    retry_digest.recheck(retry_path,data/'state')
    mode,links=retry_digest.identity[2:4]
    value=json.loads(retry,object_pairs_hook=_unique)
    _need(retry_digest.size==_CONT_AFTER['bytes'] and retry_digest.sha256==_CONT_AFTER['sha256']
          and info.st_uid==os.geteuid() and stat.S_ISREG(mode) and links==1
          and stat.S_IMODE(mode)==0o600
          and value.get('source_key')==Path(_CONT_RETRY).stem and value.get('status')=='held'
          and value.get('reason')=='sidecar_partial' and value.get('attempts')==4 and value.get('cooldown_seconds')==21600,
          'actual terminal retry bookkeeping/cooldown differs')
    log=subprocess.run(['/usr/bin/journalctl','--no-pager','-o','cat','_SYSTEMD_INVOCATION_ID='+_CONT_JOURNAL['invocation_id']],
                       capture_output=True,timeout=10,check=False)
    _need(log.returncode==0 and len(log.stdout)==_CONT_JOURNAL['bytes'] and hashlib.sha256(log.stdout).hexdigest()==_CONT_JOURNAL['sha256']
          and all(log.stdout.count(marker)==1 for marker in (b'"job_id": "af3606ec9e184db0a56aaa9ef9983c86"',
             b'tag=app-payload-2027-01-01 existing_assets=10 new_assets=0',b'tag=app-payload-latest existing_assets=987 new_assets=0',
             b'publish finished run_date=2027-01-01',b'"publication_retry": "sidecar_partial"')),
          'actual terminal same-alias retry journal proof differs')
    return files,controls


def _read_bound_hold(plan):
    ref = plan.get('publication_hold')
    if not isinstance(ref, dict) or set(ref) != {'path', 'sha256'} or ref['path'] != str(HOLD_FILE):
        raise ValueError('exact code-first publication hold reference missing')
    if HOLD_FILE.resolve() != HOLD_FILE or any(p.is_symlink() for p in (HOLD_FILE, *HOLD_FILE.parents)):
        raise ValueError('publication hold path traverses a symlink')
    fd = os.open(HOLD_FILE, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_uid != os.geteuid() or st.st_mode & 0o077 or not 0 < st.st_size <= 4096:
            raise ValueError('owner-private publication hold custody differs')
        raw = os.read(fd, 4097)
        after = os.fstat(fd)
        latest = HOLD_FILE.lstat()
        shape = lambda x: (x.st_dev, x.st_ino, x.st_size, x.st_mode, x.st_uid, x.st_nlink, x.st_mtime_ns)
        if shape(st) != shape(after) or shape(after) != shape(latest) or len(raw) != st.st_size or hashlib.sha256(raw).hexdigest() != ref['sha256']:
            raise ValueError('publication hold changed or differs from sealed bytes')
    finally:
        os.close(fd)
    h = json.loads(raw, object_pairs_hook=_unique)
    expected = {'schema': 'ar-local-code-first-publication-hold-v1', 'status': 'HELD',
                'owner_decision_sha256': OWNER_SHA, 'base_qualified_target': BASE,
                'target_commit': qualification_plan(plan)['target_commit'], 'previous_commit': PREVIOUS}
    if (set(h) != set(expected) | {'public_index_sha256', 'public_head_tag', 'public_rolling_manifest_sha256'} or
            any(h.get(k) != v for k, v in expected.items()) or
            not re.fullmatch(r'[0-9a-f]{64}', h.get('public_index_sha256', '')) or
            not re.fullmatch(r'[0-9a-f]{64}', h.get('public_rolling_manifest_sha256', '')) or
            not re.fullmatch(r'app-payload-\d{4}-\d{2}-\d{2}-r\d{6}', h.get('public_head_tag', ''))):
        raise ValueError('publication hold scope or retained public head differs')
    return ref, h


def require_bound_hold(plan):
    return _read_bound_hold(plan)[0]


def verify_public_head(plan):
    """Read the actual retained public index/head under the activation lease.

    Fixed public HTTPS, no token/key lookup, redirects or publisher invocation.
    Each request has a whole-transfer and subprocess deadline. The final index
    read rules out a selected-head transition during the manifest observations.
    """
    from app_payload_revisions_state import validate_index, validate_manifest, revision_tag, bundle_sha256
    _, held = _read_bound_hold(plan)
    delivery = 'https://ar-app-data.jkokavec.workers.dev/v1/release/'
    rolling_tag = 'app-payload-latest'
    index_path = rolling_tag + '/dates-index.json'

    def fetch(path):
        result = subprocess.run(['/usr/bin/curl', '--silent', '--show-error', '--fail',
                                 '--proto', '=https', '--connect-timeout', '8', '--max-time', '15',
                                 '--max-filesize', '1048576', delivery + path],
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=18, check=False)
        if result.returncode or not 0 < len(result.stdout) <= 1048576:
            raise ValueError('retained public head readback unavailable')
        return result.stdout

    digest = lambda raw: hashlib.sha256(raw).hexdigest()
    index_raw = fetch(index_path)
    if digest(index_raw) != held['public_index_sha256']:
        raise ValueError('retained public index changed during code-first hold')
    index = json.loads(index_raw, object_pairs_hook=_unique)
    validate_index(index, repo='yanniedog/AR-local')
    day = index['latest_date']
    head = index['revision_heads'][day]
    tag = revision_tag(day, head['revision'])
    if tag != held['public_head_tag']:
        raise ValueError('retained public selected head changed during code-first hold')
    selected_raw = fetch(tag + '/manifest.json')
    selected = json.loads(selected_raw, object_pairs_hook=_unique)
    validate_manifest(selected)
    if (digest(selected_raw) != head['manifest_sha256'] or selected.get('tag') != tag or
            selected.get('run_date') != day or bundle_sha256(selected) != head['bundle_sha256']):
        raise ValueError('retained public selected manifest differs')
    rolling_raw = fetch(rolling_tag + '/manifest.json')
    rolling = json.loads(rolling_raw, object_pairs_hook=_unique)
    validate_manifest(rolling)
    if (digest(rolling_raw) != held['public_rolling_manifest_sha256'] or
            rolling.get('run_date') != day or bundle_sha256(rolling) != head['bundle_sha256']):
        raise ValueError('retained public rolling alias differs')
    if fetch(index_path) != index_raw or require_bound_hold(plan) != plan['publication_hold']:
        raise ValueError('retained public index or hold changed during readback')
    return {'status': 'VERIFIED_RETAINED_PUBLIC_HEAD', 'index_sha256': digest(index_raw),
            'head_tag': tag, 'manifest_sha256': digest(selected_raw),
            'rolling_manifest_sha256': digest(rolling_raw), 'bundle_sha256': head['bundle_sha256']}


def publication_held():
    # Source-level default deny on this exact deployed Pi, including actual
    # detached worktrees and backfill sources importing the production code.
    # Missing/removed/invalid owner marker cannot turn the hold into permission.
    return os.name == 'posix' and (Path(__file__).resolve().is_relative_to(PI_ROOT) or (PI_ROOT / 'AR-local').exists())


def require_publication_allowed():
    if publication_held():
        raise RuntimeError('CODE_FIRST_PUBLICATION_HELD: separate protected one-shot and shipping-reader release required')


def require_gh_read_or_publication(args):
    # Actual callers use fixed argv. Only explicitly read-only shapes bypass
    # the publication gate; unknown or write-capable commands fail closed.
    words = list(args)
    if words[:2] in (['release', 'view'], ['release', 'list'], ['release', 'download'], ['auth', 'status'], ['auth', 'token']):
        return
    if words and words[0] == 'api':
        if '--method' in words:
            pos = words.index('--method')
            method = words[pos + 1] if pos + 1 < len(words) else ''
        elif '-X' in words:
            pos = words.index('-X')
            method = words[pos + 1] if pos + 1 < len(words) else ''
        else:
            method = 'GET'
        write_flags = {'-f', '-F', '--field', '--raw-field', '--input', '-X', '--method'}
        # The actual explicit GET/HEAD method is read-only, but field/input
        # flags can turn implicit GET into POST; deny any such combination.
        if method in ('GET', 'HEAD') and not any(w in write_flags - {'-X', '--method'} or w.startswith(('-f', '-F', '--field=', '--raw-field=', '--input=', '--method=', '-X')) and w not in ('-X', '--method') for w in words):
            return
    require_publication_allowed()
