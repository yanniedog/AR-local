#!/usr/bin/env node
/** Actual read-only closeout contract execution. No fabricated responses or gate writes. */
import assert from 'node:assert/strict';
import {readFileSync,readdirSync} from 'node:fs';
import {pathToFileURL} from 'node:url';
import {execFileSync} from 'node:child_process';
import {githubApi,readApiPages,readProductCi,mergedPrIdentity,PRODUCT_CI_WORKFLOWS} from './lib/pr-product-ci.mjs';
import {GENUINE_PI_ADMISSION,GENUINE_PI_WORKFLOW,RETAINED_OFFER_BOOTSTRAP_PATHS,requestsGenuinePiRoute} from './lib/pr-product-ci-policy.mjs';
import {readOpenFeedback,readMergedFeedback,mergedFeedbackViolations} from './lib/pr-merged-feedback.mjs';
import {readUniversalCheck,readMergedUniversalCheck} from './lib/pr-ci-readiness.mjs';
import {combineRequiredGate} from './lib/pr-required-gate.mjs';
const repo='yanniedog/AR-local';const sha=/^[0-9a-f]{40}$/;
function need(value,message){if(!value)throw new Error(message);}
// This test checks a real product/feedback observation, never publishes a
// required result. The existing trusted default branch gate still alone decides
// whether the exact PR can merge; its app15368 identity checks are unchanged.
function checkObservedOutcome(product,violations,combined){
  need(product.ok===true&&typeof product.failed==='boolean'&&typeof product.pending==='boolean','actual complete product evaluation unavailable');
  if(product.failed||violations.length)need(combined.status==='completed'&&combined.conclusion==='failure','actual fail-closed outcome differs');
  else if(product.pending)need(combined.status==='in_progress'&&!combined.conclusion,'unreported or pending real CI cannot become success');
  else need(combined.status==='completed'&&combined.conclusion==='success','actual completed contract differs');
}
export function verifyActualProductPolicySource(){
const advisoryWorkflowPaths = new Set([
  '.github/workflows/gemini-review.yml',
  '.github/workflows/pr-bot-presence-gate.yml',
  '.github/workflows/pr-bot-spreadsheet.yml',
  '.github/workflows/pr-closeout-monitor.yml',
  '.github/workflows/pr-review-events.yml',
]);
function hasPullRequestTrigger(source) {
  const cleaned = `${source.replace(/\r/g, '').replace(/^\s*#.*$/gm, '')}\n`;
  const on = cleaned.match(/^(?:on|'on'|"on"):[ \t]*([^\n]*)(?:\n((?:[ \t][^\n]*\n|\n)*))?/m);
  if (!on) return false;
  const inline = on[1].split('#')[0];
  if (/(?:^|[\[\{,\s'"])pull_request(?:$|[\]\}:,\s'"])/.test(inline)) return true;
  const block = on[2] || '';
  const indentation = block.match(/^( +)\S/m)?.[1] || '  ';
  return new RegExp(`^${indentation}(?:pull_request|'pull_request'|"pull_request")\\s*:`, 'm').test(block);
}
function unclassifiedPrWorkflows(entries) {
  const productPaths = new Set(PRODUCT_CI_WORKFLOWS.map((item) => item.path));
  return entries.filter((item) => hasPullRequestTrigger(item.source) &&
    !productPaths.has(item.path) && !advisoryWorkflowPaths.has(item.path)).map((item) => item.path);
}
const workflowDirectory = new URL('../.github/workflows/', import.meta.url);
const workflowInventory = readdirSync(workflowDirectory).filter((name) => /\.ya?ml$/.test(name))
  .map((name) => ({ path: `.github/workflows/${name}`, source: readFileSync(new URL(name, workflowDirectory), 'utf8') }));
assert.deepEqual(unclassifiedPrWorkflows(workflowInventory), [], 'Every pull_request workflow must be registered as product CI or explicitly advisory/reporting');
// Guard policy drift with the real workflow triggers, not test-only copies.
const reporterSource = readFileSync(new URL('../.github/workflows/pr-bot-feedback-check.yml', import.meta.url), 'utf8');
const reporterNames = reporterSource.match(/^\s+workflows: \[([^\]]+)\]/m)?.[1].split(',').map((name) => name.trim()) || [];
for (const expected of PRODUCT_CI_WORKFLOWS) {
  assert.ok(reporterNames.includes(expected.name), `${expected.name} completion must refresh the required gate`);
  // The reviewed trust-root migration is adopted before its exact product source.
  // Only this named new workflow may be absent for that one intermediate state;
  // real existing workflows and reporter required contexts remain unchanged.
  if(expected===GENUINE_PI_WORKFLOW && !workflowInventory.some(row=>row.path===expected.path)) {
    const pending=Object.entries(GENUINE_PI_ADMISSION.bootstrapFiles);
    assert.ok(GENUINE_PI_ADMISSION.enabled && pending.length>0,'unadmitted genuine workflow absent');
    const raw=execFileSync('git',['ls-tree','-r','-z','HEAD'],{encoding:'utf8',timeout:30000,maxBuffer:16*1024*1024}).split('\0');
    assert.equal(raw.pop(),'','complete actual bootstrap predecessor inventory required');
    const tree=new Map(raw.map(row=>{const i=row.indexOf('\t'),[mode,type,sha]=row.slice(0,i).split(' ');return [row.slice(i+1),{mode,type,sha}];}));
    for(const [path,entry] of pending) {
      const actual=tree.get(path);
      if(entry.status==='added')assert.equal(actual,undefined,'partial or removed genuine migration: '+path);
      else assert.deepEqual(actual,{mode:entry.prior_mode,type:'blob',sha:entry.prior_blob},'genuine pending predecessor changed: '+path);
    }
    continue;
  }
  const source = readFileSync(new URL(`../${expected.path}`, import.meta.url), 'utf8');
  const declaredName = source.match(/^name:\s*(.+)$/m)?.[1].trim();
  assert.equal(declaredName, expected.name, `${expected.path} declared workflow name must match the CI policy and completion trigger`);
  for (const event of ['pull_request', 'push']) {
    const section = source.split(new RegExp(`^  ${event}:`, 'm'))[1]?.split(/^\S|^  [a-z_]+:/m)[0];
    assert.ok(section, `${expected.name} has ${event} trigger`);
    const paths = section.split('paths:')[1];
    assert.ok(paths, `${expected.name} has paths policy`);
    const actual = [...paths.matchAll(/'([^']+)'/g)].map((match) => match[1]);
    assert.deepEqual(actual.sort(), [...expected.paths].sort(), `${expected.name} ${event} path policy drift`);
  }
  const jobs=source.split(/^jobs:\s*$/m)[1];assert.ok(jobs,`${expected.name} jobs unavailable`);
  const headers=[...jobs.matchAll(/^  ([A-Za-z0-9_-]+):\s*$/gm)];const available=new Set();
  for(const [i,header] of headers.entries()){
    const block=jobs.slice(header.index,headers[i+1]?.index ?? jobs.length);
    const name=block.match(/^    name:\s*(.+)$/m)?.[1].trim()||header[1];
    const matrix=block.match(/^      matrix:\s*\n((?:^        [^\n]+\n?)+)/m)?.[1];
    if(!matrix){available.add(name);continue;}
    const axes=[...matrix.matchAll(/^        [A-Za-z0-9_-]+:\s*\[([^\]]+)\]\s*$/gm)].map(m=>m[1].split(',').map(v=>v.trim().replace(/^['"]|['"]$/g,'')));
    assert.ok(axes.length>0&&!/\b(?:include|exclude):/.test(matrix),`${expected.name} unsupported matrix job source`);
    let combinations=[[]];for(const axis of axes)combinations=combinations.flatMap(c=>axis.map(v=>[...c,v]));
    for(const combo of combinations)available.add(`${name} (${combo.join(', ')})`);
  }
  for(const job of expected.jobs)assert.ok(available.has(job),`${expected.name} expected job absent from actual source: ${job}`);
}

}

function run(){
  verifyActualProductPolicySource();
  const env=process.env,args=process.argv.slice(2),local=args[0]==='--pr'&&args.length===2&&/^[1-9][0-9]*$/.test(args[1]);
  need(local||args.length===0,'Use --pr <actual PR number> for local genuine verification');
  const actualCheckout=execFileSync('git',['rev-parse','HEAD'],{encoding:'utf8',timeout:10000}).trim();
  let event=null,eventName;
  if(local){const origin=execFileSync('git',['remote','get-url','origin'],{encoding:'utf8',timeout:10000}).trim();need(['https://github.com/yanniedog/AR-local.git','https://github.com/yanniedog/AR-local','git@github.com:yanniedog/AR-local.git'].includes(origin),'exact ordinary local repository required');eventName='local-pr';}
  else{need(env.GITHUB_REPOSITORY===repo&&sha.test(env.GITHUB_SHA||'')&&env.GITHUB_EVENT_PATH&&actualCheckout===env.GITHUB_SHA,'actual GitHub workflow checkout/event identity required');event=JSON.parse(readFileSync(env.GITHUB_EVENT_PATH,'utf8'));need(event.repository?.full_name===repo,'actual event repository differs');eventName=env.GITHUB_EVENT_NAME;}
  const prefix=`repos/${repo}`;const repository=githubApi(prefix);need(repository.full_name===repo&&repository.default_branch==='main','actual default branch identity differs');
  let pr,head,merge,identity,violations,threadCount;
  if(eventName==='pull_request'||eventName==='local-pr'){
    pr=local?githubApi(`${prefix}/pulls/${Number(args[1])}`):event.pull_request;need(pr?.number===(local?Number(args[1]):event.number)&&pr.base?.repo?.full_name===repo&&pr.base.ref===repository.default_branch&&sha.test(pr.head?.sha||'')&&sha.test(pr.base?.sha||''),'actual PR source identity differs');head=pr.head.sha;if(local){need(actualCheckout===head,'local checkout must be exact actual PR head');need(!execFileSync('git',['status','--porcelain','--untracked-files=all'],{encoding:'utf8',timeout:10000}).trim(),'local actual PR checkout must be clean');}
    const current=githubApi(`${prefix}/pulls/${pr.number}`);need(current.state==='open'&&current.head.sha===head&&current.base.sha===pr.base.sha,'PR moved since workflow event; rerun on current identity');
    const feedback=readOpenFeedback(repo,pr.number,{headSha:head,baseRef:pr.base.ref});threadCount=feedback.length;violations=mergedFeedbackViolations(feedback);
  }else if(eventName==='push'){
    need(env.GITHUB_REF==='refs/heads/main'&&event.ref===env.GITHUB_REF&&event.after===env.GITHUB_SHA,'actual default push identity differs');merge=env.GITHUB_SHA;
    const associated=readApiPages(githubApi,`${prefix}/commits/${merge}/pulls`,null);const exact=associated.filter(x=>x.base?.repo?.full_name===repo&&x.base.ref===repository.default_branch&&x.merge_commit_sha===merge);
    need(exact.length===1,'no unique real merged PR for exact default commit');pr=githubApi(`${prefix}/pulls/${exact[0].number}`);head=pr.head.sha;identity=mergedPrIdentity(pr,repo,pr.number,repository.default_branch,head,merge);
    const feedback=readMergedFeedback(repo,pr.number,identity);threadCount=feedback.length;violations=mergedFeedbackViolations(feedback);
  }else throw new Error('ordinary actual PR or main push event required');
  const product=readProductCi(pr.number,{repository:repo,expectedHeadSha:head,...(merge?{expectedMergeSha:merge}:{})});
  need(product.headSha===head&&product.baseRef===repository.default_branch&&product.baseSha===pr.base.sha,'actual current product identity differs');
  // Exercise the exact migration selector only against real PR files and
  // actual authenticated product checks; no manufactured head/tree/run.
  const paired=Object.keys(GENUINE_PI_ADMISSION.bootstrapFiles), workflow=GENUINE_PI_WORKFLOW.path;
  if(paired.length===2){
    const counterparts=paired.filter(path=>path!==workflow);
    need(paired.includes(workflow)&&counterparts.length===1&&
      ['pi_shared_task.py','pi_code_first_publication_hold.py'].includes(counterparts[0]),
      'unknown or incomplete exact paired migration admission');
    const counterpart=counterparts[0];
    const files=readApiPages(githubApi,`${prefix}/pulls/${pr.number}/files`,null,{maxPages:31});
    need(files.length===pr.changed_files,'actual paired route changed-file inventory incomplete');
    const names=files.flatMap(file=>[file.filename,file.previous_filename].filter(Boolean));
    if(names.includes(counterpart)||names.includes(workflow)){
      const exact=files.length===2&&names.length===2&&new Set(names).size===2&&
        names.includes(counterpart)&&names.includes(workflow)&&files.every(file=>{
          const expected=GENUINE_PI_ADMISSION.bootstrapFiles[file.filename];
          return expected&&file.status===expected.status&&file.sha===expected.sha&&!file.previous_filename;
        });
      if(!exact)need(product.ok===false,'unpaired/extended trust-root migration must fail closed');
      else if(product.ok===true)assert.deepEqual(product.checks.map(check=>check.name).sort(),
        ['app-ci',GENUINE_PI_WORKFLOW.name,'pr-closeout-ci'].sort(),'actual exact paired migration must retain all three checks');
      // Existing checkObservedOutcome below rejects failed/unavailable
      // source evidence, including an exact path pair with a wrong tree.
    }
  }
  // The current reviewed retained-offer admission must have exactly these
  // five paths. Verify the inventory independently of the route predicate
  // under test; neither a false predicate nor a shortened map can skip it.
  const retainedOfferExpected = [
    '.github/workflows/arm64-pi-upgrade-rehearsal.yml', 'app_payload_build.py',
    'app_payload_offer_journal.py', 'pi_cdr_quality_activate.py', 'pi_daily_sync.py',
  ];
  need(paired.length===5&&RETAINED_OFFER_BOOTSTRAP_PATHS.length===5&&
    retainedOfferExpected.every(path=>paired.includes(path)&&RETAINED_OFFER_BOOTSTRAP_PATHS.includes(path)),
    'unknown or incomplete exact retained-offer migration admission');
  const retainedFiles=readApiPages(githubApi,`${prefix}/pulls/${pr.number}/files`,null,{maxPages:31});
  need(retainedFiles.length===pr.changed_files,'actual retained-offer changed-file inventory incomplete');
  const retainedNames=retainedFiles.flatMap(file=>[file.filename,file.previous_filename].filter(Boolean));
  const exactRetainedInventory=retainedFiles.length===5&&retainedNames.length===5&&new Set(retainedNames).size===5&&
    retainedOfferExpected.every(path=>retainedNames.includes(path));
  const retainedOfferProducerPostimages = {
    'app_payload_build.py':'757d742f9188ecfc1843fbfb89336e40e3d2c83a',
    'app_payload_offer_journal.py':'83253318c7f99238d6f8ab9957b617a807e4a64c',
    'pi_daily_sync.py':'7e514f79ca53f0913ce5313825a3d97b8b434b19',
  };
  need(Object.entries(retainedOfferProducerPostimages).every(([path,blob])=>GENUINE_PI_ADMISSION.bootstrapFiles[path]?.sha===blob),
    'reviewed retained-offer producer postimage pins differ');
  // Independently retain retired known V3 fragment denial without admitting it.
  const retiredRetainedOfferProducerPostimages = {
  'app_payload_build.py':'83eb16fd459c5df16d42a1a66c7d285ec7f70aea',
  'app_payload_offer_journal.py':'13bfc563f2403ed3bcf50f77647a1ff1a0240b60',
  'pi_daily_sync.py':'fefeda5d6cdf51c33b0aa04fb61d3cb9b7ee7098',
  };
  const retainedProducerRecords=retainedFiles.filter(file=>file.status!=='removed'&&
    [file.filename,file.previous_filename].some(path=>Object.hasOwn(retainedOfferProducerPostimages,path)&&
      (file.sha===retainedOfferProducerPostimages[path]||file.sha===retiredRetainedOfferProducerPostimages[path])));
  // Check each genuine observed file record independently: the full five-path
  // bootstrap predicate could otherwise mask a broken producer-fragment route.
  for(const file of retainedProducerRecords)
    need(requestsGenuinePiRoute([file]),'actual retained-offer producer record did not independently request genuine Pi route');
  const touchesRetainedProducerPostimage=retainedProducerRecords.length>0;
  const touchesRetainedTrustRoot=retainedNames.includes(workflow)||retainedNames.includes('pi_cdr_quality_activate.py');
  if(exactRetainedInventory||touchesRetainedTrustRoot||touchesRetainedProducerPostimage){
    need(requestsGenuinePiRoute(retainedFiles),'actual retained-offer trust-root inventory did not request genuine Pi route');
    const exact=exactRetainedInventory&&retainedFiles.every(file=>{
      const expected=GENUINE_PI_ADMISSION.bootstrapFiles[file.filename];
      return expected&&file.status===expected.status&&file.sha===expected.sha&&!file.previous_filename;
    });
    if(!exact)need(product.ok===false,'unpaired/extended retained-offer migration must fail closed');
    else if(product.ok===true)assert.deepEqual(product.checks.map(check=>check.name).sort(),
      ['app-ci',GENUINE_PI_WORKFLOW.name,'pr-closeout-ci'].sort(),'exact retained-offer migration must retain all three checks');
  }
  const combined=combineRequiredGate(product,violations);checkObservedOutcome(product,violations,combined);
  const observeGate=()=>merge?readMergedUniversalCheck(pr.number,{repository:repo,headSha:head,mergeSha:merge}):readUniversalCheck(pr.number,{repository:repo,headSha:head});
  const universal=observeGate();need(universal.appId===15368&&['pass','pending','fail'].includes(universal.bucket),'actual universal check source differs');
  // The trusted reporter is asynchronous. Pending/failure is conservative, but
  // never accept a reported pass for an actually pending or refused candidate.
  need(universal.bucket!=='pass'||combined.conclusion==='success','trusted check is more permissive than actual required outcome');
  const final=githubApi(`${prefix}/pulls/${pr.number}`);need(final.head.sha===head&&final.base.sha===pr.base.sha&&final.state===(merge?'closed':'open')&&(!merge||final.merge_commit_sha===merge),'actual PR changed during contract observation');
  const finalUniversal=observeGate();need(['appId','id','bucket','state','startedAt','completedAt'].every(k=>finalUniversal[k]===universal[k]),'trusted required check changed during actual observation; rerun current evidence');
  if(merge)need(combined.conclusion==='success'&&finalUniversal.bucket==='pass','actual merged PR closeout no longer passes; monitor follow-up required');
  // A PR can honestly have a pending/failed release decision (including this
  // contract job still running). That observation is NOT a product pass and
  // this read-only test never updates the trusted required check.
  console.log(JSON.stringify({result:'PASS_GENUINE_CLOSEOUT_READ_CONTRACT',scope:'actual complete read and fail-closed classification, not merge authorization',event:eventName,repo,pr:pr.number,head,base:pr.base.sha,merge:merge??null,actual_product:product.checks,actual_feedback_threads:threadCount,actual_feedback_violations:violations.length,actual_gate:universal.bucket,actual_release_decision:combined.conclusion||combined.status,gate_publication:false}));
}
if(process.argv[1]&&import.meta.url===pathToFileURL(process.argv[1]).href){try{run();}catch(e){console.error(JSON.stringify({result:'HOLD',reason:String(e.message).slice(0,160),gate_publication:false}));process.exitCode=2;}}
