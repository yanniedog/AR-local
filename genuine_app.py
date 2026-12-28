"""Read-only genuine native financial gate for the exact private candidate core.

The acceptance conditions use the actual AR-app rate_evidence.py classification
at 3d97f9b8175c807ee03e1f70e3947a11522ba147, without invoking its legacy tests.
No report is produced or changed here. A sampled native success is not itself
full physical-device or source-audit acceptance.
"""
from __future__ import annotations
from collections import Counter
import argparse,hashlib,json,re
from pathlib import Path
HEX=re.compile('[0-9a-f]{64}')
SECTIONS={'Mortgage','Savings','TD'}

class Hold(ValueError): pass

def need(x,msg):
    if not x:raise Hold(msg)

def load(path,expected):
    path=Path(path);need(path.is_absolute() and path.resolve()==path and path.is_file() and not path.is_symlink(),'noncanonical evidence')
    raw=path.read_bytes();need(0<len(raw)<=16*1024*1024 and HEX.fullmatch(expected) and hashlib.sha256(raw).hexdigest()==expected,'exact evidence byte identity differs')
    def unique(pairs):
        d={}
        for k,v in pairs:
            need(k not in d,'duplicate evidence field');d[k]=v
        return d
    return json.loads(raw,object_pairs_hook=unique)

def validate_rate_evidence(report, *, core_sha256, run_date):
    need(report.get('schema')==1 and HEX.fullmatch(core_sha256) and report.get('shownDate')==run_date,'native report date/schema differs')
    need(report.get('captureBinding')=='core_sha256' and report.get('source',{}).get('sha256')==core_sha256,'native capture not bound to exact candidate core')
    checkpoints=report['checkpoints'];quotes=report['quotes'];banks=report['banks'];retail=report['retail'];movements=report['movements']
    need(isinstance(checkpoints,list) and checkpoints and len(quotes)==3 and banks and isinstance(retail,list) and isinstance(movements,list),'native evidence inventory incomplete')
    need(set(report['sectionCoverage'])==SECTIONS and {c['section'] for c in checkpoints}==SECTIONS and {q['section'] for q in quotes}==SECTIONS,'required native section or quote evidence absent')
    rows=[r for c in checkpoints for r in c['rows']];need(rows and all(c['rows'] for c in checkpoints),'native checkpoint empty')
    counts=Counter();retail_counts=Counter()
    for bank in banks:counts.update(bank.get('counts',{}))
    for page in retail:retail_counts.update(page.get('counts',{}))
    row_counts=Counter(r['state'] for r in rows);movement_counts=Counter(m['state'] for m in movements);product_counts=Counter(b['state'] for b in banks)
    missing=sum(len(b.get('missingBalanceBands',[])) for b in banks)
    need(dict(row_counts)==report['rowStates'] and dict(movement_counts)==report['movementStates'] and dict(counts)==report['bankRowStates'] and dict(product_counts)==report['bankProductStates'] and dict(retail_counts)==report['retailStates'] and missing==report['missingBalanceBandCount'],'native summary differs from raw observations')
    findings=bool(retail_counts['retail_rate_differs'] or retail_counts['payment_frequency_differs'] or any(c['errors'] for c in checkpoints) or movement_counts['movement_differs'] or counts['value_absent'] or counts['payment_frequency_differs'] or counts['retail_scope_differs'] or any(q['state']=='detail_differs' for q in quotes) or (report.get('marketLaunch') or {}).get('errors'))
    incomplete=bool(missing or retail_counts['unverified'] or any(p.get('error') or p.get('missingProducts') for p in retail) or any(q['state']!='matched' for q in quotes) or any(r['state']!='matched' for r in rows) or any(b['state']!='read' for b in banks) or any(counts[k] for k in ('unmatched_scope','source_unit_unverified','source_payment_conflict','source_payment_unverified','retail_scope_unverified')) or movement_counts['history_unavailable'] or movement_counts['best_tier_conditions_changed'])
    outcome='findings' if findings else 'incomplete' if incomplete else 'sample_matched'
    need(report.get('outcome')==outcome,'native report outcome differs from actual evaluator conditions')
    need(outcome=='sample_matched',f'actual native financial gate {outcome}: conflicts={counts["source_payment_conflict"]}, unknown={counts["source_payment_unverified"]}, unmatched={counts["unmatched_scope"]}')
    return {'result':'PASS_NATIVE_SAMPLED_FINANCIAL','core_sha256':core_sha256,'run_date':run_date,'matched_rows':row_counts['matched'],'quotes':len(quotes),'bank_products':len(banks)}

def validate_headless_reader(audit, *, manifest, manifest_sha256, app_commit):
    """Extra existing shipping-app checks, beyond full candidate asset bytes."""
    need(audit.get('app_commit')==app_commit and audit.get('manifest_sha256')==manifest_sha256
         and audit.get('payload_revision')==manifest.get('payload_revision'),'headless reader provenance/revision differs')
    rows=audit['checks']
    checks={r['code']:r for r in rows}
    need(len(checks)==len(rows),'duplicate headless check')
    def metrics(code, status='pass'):
        row=checks.get(code,{})
        need(row.get('status')==status and isinstance(row.get('metrics'),dict),f'actual headless reader check {code} missing or failed')
        return row['metrics']
    def zero(m, keys):
        return all(type(m.get(k)) is int and m[k]==0 for k in keys)
    def positive(m,key):
        return type(m.get(key)) is int and m[key]>0
    m=metrics('payload-run-identity')
    need(m.get('validCoreRunDate') is True and m.get('indexLag') is False and positive(m,'comparisons') and zero(m,('mismatches',)), 'candidate run identity incomplete')
    m=metrics('rate-values')
    need(positive(m,'rows') and zero(m,('invalidHeadlineRates','invalidOptionalRates')),'candidate rate values incomplete')
    m=metrics('exact-tier-identities')
    need(positive(m,'products') and zero(m,('missingProductKeys','missingRowIdentity','ineligibleExactRows','ambiguousMultiTierProducts','duplicateExactTiers')),'candidate exact financial tier identity incomplete')
    m=metrics('ribbon-reconciliation')
    need(m.get('checkedSections')==3 and m.get('accountingPresent') is True and m.get('accountingValid') is True
         and m.get('declaredCountComparisons')==3 and zero(m,('invalidSections','declaredCountMismatches')), 'candidate source accounting incomplete')
    row=checks.get('details-completeness',{})
    need(row.get('status') in {'pass','warn'} and isinstance(row.get('metrics'),dict),'candidate detailed product evidence incomplete')
    m=row['metrics']
    need(m.get('runMatches') is True and m.get('impossibleCounts') is False and positive(m,'coreProducts')
         and m.get('matchedProducts')==m['coreProducts'] and zero(m,('missingProducts',))
         and type(m.get('orphanProducts')) is int and m['orphanProducts']>=0
         and m.get('explainedOrphanProducts')==m['orphanProducts']
         and m.get('detailProducts')==m['matchedProducts']+m['orphanProducts'],'candidate detailed product identity/count mismatch')
    return {'result':'PASS_EXACT_HEADLESS_READER_ACCOUNTING','manifest_sha256':manifest_sha256}

def revision_identity(manifest,index,manifest_sha256):
    """Actual published protocol-v1 manifest and selected-head binding."""
    from datetime import date
    d=manifest['run_date'];need(date.fromisoformat(d).isoformat()==d,'invalid source date')
    revision=manifest['payload_revision'];n=revision['revision']
    need(type(n) is int and n>=1 and revision['schema_version']==1 and manifest['repo']=='yanniedog/AR-local','actual revision protocol/repository differs')
    parent=revision['parent_revision']
    need(parent is None or type(parent) is int and 0<parent<n,'actual parent revision invalid')
    tag=f'app-payload-{d}-r{n:06d}';prefix=f'https://github.com/yanniedog/AR-local/releases/download/{tag}/'
    need(manifest['tag']==tag and index['revision_protocol']==1,'actual revision tag/protocol differs')
    head=index['revision_heads'][d]
    need(head['manifest_sha256']==manifest_sha256 and head['manifest_url']==prefix+'manifest.json'
         and head['revision']==n and head['generation_id']==revision['generation_id'] and bool(head['generation_id'])
         and head['bundle_sha256']==revision['bundle_sha256'] and HEX.fullmatch(head['bundle_sha256']),'actual selected revision head differs')
    need({'core','details'}<=set(manifest['files']),'actual selected required assets missing')
    for a in manifest['files'].values():
        need(re.fullmatch(r'[A-Za-z0-9_.-]+',a['name']) and a['name'] not in {'.','..'} and a['url']==prefix+a['name']
             and HEX.fullmatch(a['sha256']) and type(a['bytes']) is int and 0<a['bytes']<=64*1024*1024,'actual revision asset descriptor differs')
    return head

# The native observer source is not a candidate-supplied self-assertion.
OBSERVER_SHA='7037f51ff9a944d75ed9092a8f9611603e99c4dc1beffd50308b55375db20a58'

def validate_native_phase_chain(binding, *, app_commit, checked):
    """Parse actual phase receipts and their retained original/native artifacts.

    The observer is phase-only. This cannot itself prove production-reader
    refusals. The root-protected acceptance must bind that separate actual
    execution too, and cannot substitute a scoped historical Jest supplement.
    """
    need(binding['observer']['sha256']==OBSERVER_SHA,'native observer source is not the reviewed exact capture')
    checked(binding['observer'])
    provenance=load(checked(binding['apk_provenance']),binding['apk_provenance']['sha256'])
    # Existing public-release deposition schema; actual installed archive bytes
    # and source commit are bound by the root-protected receipt.
    apk=checked(binding['apk'])
    need(provenance['sourceSha']==app_commit and provenance['apkSha256']==binding['apk']['sha256']
         and apk.is_file() and provenance.get('assetId') and provenance.get('assetUrl'),'shipping APK source/provenance missing')
    expected_apk=binding['apk']['sha256']
    prior=None;first=None;old=None;new=None
    for phase in ('cold','old','new','restart'):
        item=binding['phases'][phase];ref=item['receipt']
        p=load(checked(ref),ref['sha256'])
        need(p.get('status')=='OBSERVED_NATIVE_PHASE_ONLY' and p.get('phase')==phase
             and p['apk_source_commit']==app_commit and p['apk_sha256']==expected_apk
             and isinstance(p.get('serial'),str) and bool(p['serial']),'actual native phase identity differs')
        if first is None:first=p['serial']
        need(p['serial']==first,'native capture changed device')
        if phase=='cold':
            need(p.get('cache_listing_empty') is True and type(p.get('cache_listing_exit')) is int and 0<=p['cache_listing_exit']<=255 and p.get('pid') is None,'actual cold cache absence not proved')
        else:
            need(p.get('previous_receipt_sha256')==prior and isinstance(p.get('pid'),str) and p['pid'].isascii() and p['pid'].isdecimal() and int(p['pid'])>0,'native receipt chain or foreground PID differs')
            mref=item['manifest'];iref=item['index']
            m=load(checked(mref),mref['sha256']);idx=load(checked(iref),iref['sha256'])
            head=revision_identity(m,idx,mref['sha256'])
            need(p['head']==head and p['date']==m['run_date'] and p['revision']==head['revision']
                 and p['manifest_sha256']==mref['sha256'] and p['index_sha256']==iref['sha256'],'actual native selected revision differs')
            # Actual shipping cache.ts stores raw decompressed coreText
            # inside core-bundle.json, not a gzip copy. Details are stored as
            # their verified compressed bytes. Bind the real native formats.
            import gzip
            for name in ('core','details'):
                descriptor=m['files'][name];original=item[name]
                need(original['sha256']==descriptor['sha256']==p[name+'_sha']
                     and checked(original).stat().st_size==descriptor['bytes'],'actual selected original asset differs')
            detail=item['native_details']
            need(detail['sha256']==p['details_sha'] and checked(detail).stat().st_size==m['files']['details']['bytes'],'actual native compressed details differ')
            core_path=checked(item['core']);bundle_path=checked(item['native_core_bundle'])
            # The original core cap is unchanged; native cache wraps that raw text with bounded metadata.
            meta_limit=512*1024
            wrapper_prefix='{"meta":';wrapper_divider=',"core":'
            wrapper_limit=64*1024*1024+meta_limit+len((wrapper_prefix+wrapper_divider+'}').encode('utf-8'))
            need(0<bundle_path.stat().st_size<=wrapper_limit,'actual native core bundle exceeds bounded wrapper read')
            with gzip.open(core_path,'rb') as stream:core_text=stream.read(64*1024*1024+1)
            need(0<len(core_text)<=64*1024*1024,'actual core original exceeds bounded expanded read')
            bundle_text=bundle_path.read_bytes().decode('utf-8','strict')
            need(bundle_text.startswith(wrapper_prefix),'actual native core wrapper format differs')
            def unique_pairs(pairs):
                obj={}
                for key,value in pairs:
                    need(key not in obj,'duplicate native core wrapper JSON key')
                    obj[key]=value
                return obj
            decoder=json.JSONDecoder(object_pairs_hook=unique_pairs)
            metadata,meta_end=decoder.raw_decode(bundle_text,len(wrapper_prefix))
            need(bundle_text.startswith(wrapper_divider,meta_end) and 0<len(bundle_text[len(wrapper_prefix):meta_end].encode('utf-8'))<=meta_limit,
                 'actual native core wrapper metadata exceeds bounded read')
            core_start=meta_end+len(wrapper_divider)
            need(bundle_text.endswith('}') and 0<len(bundle_text[core_start:-1].encode('utf-8'))<=64*1024*1024,
                 'actual native core wrapper core span exceeds bounded expanded read')
            core_json_start=core_start
            while core_json_start<len(bundle_text)-1 and bundle_text[core_json_start] in ' \t\r\n':core_json_start+=1
            core_value,core_end=decoder.raw_decode(bundle_text,core_json_start)
            need(core_end<=len(bundle_text)-1 and all(ch in ' \t\r\n' for ch in bundle_text[core_end:-1]),
                 'actual native core wrapper fields differ')
            native_bundle={'meta':metadata,'core':core_value}
            need(native_bundle['meta']['coreSha']==p['core_sha'] and native_bundle['meta']['manifest']==m
                 and native_bundle['core']==json.loads(core_text),'actual native core bundle differs from selected original')
            need(p['details_bytes']==m['files']['details']['bytes'],'actual observed details size differs')
            metaref=item['native_meta'];meta=load(checked(metaref),metaref['sha256'])
            need(p['native_meta_sha256']==metaref['sha256'] and meta['manifest']==m and meta['source']=='remote'
                 and meta['coreSha']==p['core_sha'] and meta['detailsSha']==p['details_sha']
                 and meta['historyDatesIndex']['revision_heads'][p['date']]==head,'actual native metadata differs')
            if phase=='old':old=p
            if phase=='new':
                need(old['date']==p['date'] and old['revision']<p['revision'] and old['pid']==p['pid'],'real same-day forward selection or process continuity absent')
                new=p
            if phase=='restart':
                need(new['pid']!=p['pid'] and all(new[k]==p[k] for k in ('date','revision','head','manifest_sha256','index_sha256','core_sha','details_sha')),'real restart retained selection absent')
        prior=ref['sha256']
    return {'result':'PASS_NATIVE_SAME_DAY_SELECTION_RETENTION','app_commit':app_commit,'apk_sha256':expected_apk}


def validate_reader_refusals(binding, *, app_commit, checked):
    """Parse actual shipping-reader execution, using the same original phase inputs."""
    evidence=binding['production_reader']
    need(evidence['runner']['sha256']=='fca5e075bd1da84fe3928613470abbe5516e54d3e5deaacbc56baa401a32b9ae',
         'production revision replay is not the reviewed exact command')
    checked(evidence['runner'])
    checked(evidence['revision_source'])
    result=load(checked(evidence['stdout']),evidence['stdout']['sha256'])
    need(result.get('schema')=='ar-app-genuine-revision-reader-v1' and result.get('source_commit')==app_commit
         and result.get('clean_source') is True and result.get('revision_source_sha256')==evidence['revision_source']['sha256'],
         'actual shipping reader source/result binding missing')
    for phase in ('old','new'):
        item=binding['phases'][phase];ref=item['receipt']
        observed=load(checked(ref),ref['sha256'])
        need(result[phase]=={'manifest_sha256':item['manifest']['sha256'],'index_sha256':item['index']['sha256'],'head':observed['head']},
             'actual shipping-reader replay used other original inputs')
    need(result['actual_refusals']=={
        'stale':'Selected payload revision is stale; retaining verified data',
        'old_body_new_head':'Selected payload manifest binding mismatch',
        'new_body_old_head':'Selected payload manifest binding mismatch'},
        'actual shipping reader stale/mixed rejection missing')

def main():
 p=argparse.ArgumentParser(description=__doc__);p.add_argument('--report',required=True,type=Path);p.add_argument('--report-sha256',required=True);p.add_argument('--candidate-core-sha256',required=True);p.add_argument('--run-date',required=True);a=p.parse_args()
 try: print(json.dumps(validate_rate_evidence(load(a.report,a.report_sha256),core_sha256=a.candidate_core_sha256,run_date=a.run_date),sort_keys=True));return 0
 except (OSError,ValueError,KeyError,TypeError) as e:print(json.dumps({'result':'HOLD','reason':str(e)},sort_keys=True));return 2
if __name__=='__main__':raise SystemExit(main())
