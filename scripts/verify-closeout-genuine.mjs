#!/usr/bin/env node
/** Actual read-only closeout contract execution. No fabricated responses or gate writes. */
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {execFileSync} from 'node:child_process';
import {githubApi,readApiPages,readProductCi,mergedPrIdentity} from './lib/pr-product-ci.mjs';
import {readOpenFeedback,readMergedFeedback,mergedFeedbackViolations} from './lib/pr-merged-feedback.mjs';
import {readUniversalCheck} from './lib/pr-ci-readiness.mjs';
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
function run(){
  const env=process.env;need(env.GITHUB_REPOSITORY===repo&&sha.test(env.GITHUB_SHA||'')&&env.GITHUB_EVENT_PATH,'actual GitHub workflow identity required');
  const actualCheckout=execFileSync('git',['rev-parse','HEAD'],{encoding:'utf8',timeout:10000}).trim();need(actualCheckout===env.GITHUB_SHA,'actual checkout/event commit differs');
  const event=JSON.parse(readFileSync(env.GITHUB_EVENT_PATH,'utf8'));need(event.repository?.full_name===repo,'actual event repository differs');
  const prefix=`repos/${repo}`;const repository=githubApi(prefix);need(repository.full_name===repo&&repository.default_branch==='main','actual default branch identity differs');
  let pr,head,merge,identity,violations,threadCount;
  if(env.GITHUB_EVENT_NAME==='pull_request'){
    pr=event.pull_request;need(pr?.number===event.number&&pr.base?.repo?.full_name===repo&&pr.base.ref===repository.default_branch&&sha.test(pr.head?.sha||'')&&sha.test(pr.base?.sha||''),'actual PR event identity differs');head=pr.head.sha;
    const current=githubApi(`${prefix}/pulls/${pr.number}`);need(current.state==='open'&&current.head.sha===head&&current.base.sha===pr.base.sha,'PR moved since workflow event; rerun on current identity');
    const feedback=readOpenFeedback(repo,pr.number,{headSha:head,baseRef:pr.base.ref});threadCount=feedback.length;violations=mergedFeedbackViolations(feedback);
  }else if(env.GITHUB_EVENT_NAME==='push'){
    need(env.GITHUB_REF==='refs/heads/main'&&event.ref===env.GITHUB_REF&&event.after===env.GITHUB_SHA,'actual default push identity differs');merge=env.GITHUB_SHA;
    const associated=readApiPages(githubApi,`${prefix}/commits/${merge}/pulls`,null);const exact=associated.filter(x=>x.base?.repo?.full_name===repo&&x.base.ref===repository.default_branch&&x.merge_commit_sha===merge);
    need(exact.length===1,'no unique real merged PR for exact default commit');pr=githubApi(`${prefix}/pulls/${exact[0].number}`);head=pr.head.sha;identity=mergedPrIdentity(pr,repo,pr.number,repository.default_branch,head,merge);
    const feedback=readMergedFeedback(repo,pr.number,identity);threadCount=feedback.length;violations=mergedFeedbackViolations(feedback);
  }else throw new Error('ordinary actual PR or main push event required');
  const product=readProductCi(pr.number,{repository:repo,expectedHeadSha:head,...(merge?{expectedMergeSha:merge}:{})});
  need(product.headSha===head&&product.baseRef===repository.default_branch&&product.baseSha===pr.base.sha,'actual current product identity differs');
  const combined=combineRequiredGate(product,violations);checkObservedOutcome(product,violations,combined);
  const universal=readUniversalCheck(pr.number,{repository:repo,headSha:head});need(universal.appId===15368&&['pass','pending','fail'].includes(universal.bucket),'actual universal check source differs');
  const final=githubApi(`${prefix}/pulls/${pr.number}`);need(final.head.sha===head&&final.base.sha===pr.base.sha&&final.state===(merge?'closed':'open')&&(!merge||final.merge_commit_sha===merge),'actual PR changed during contract observation');
  if(merge)need(combined.conclusion==='success'&&universal.bucket==='pass','actual merged PR closeout no longer passes; monitor follow-up required');
  // A PR can honestly have a pending/failed release decision (including this
  // contract job still running). That observation is NOT a product pass and
  // this read-only test never updates the trusted required check.
  console.log(JSON.stringify({result:'PASS_GENUINE_CLOSEOUT_READ_CONTRACT',scope:'actual complete read and fail-closed classification, not merge authorization',event:env.GITHUB_EVENT_NAME,repo,pr:pr.number,head,base:pr.base.sha,merge:merge??null,actual_product:product.checks,actual_feedback_threads:threadCount,actual_feedback_violations:violations.length,actual_gate:universal.bucket,actual_release_decision:combined.conclusion||combined.status,gate_publication:false}));
}
try{run();}catch(e){console.error(JSON.stringify({result:'HOLD',reason:String(e.message).slice(0,160),gate_publication:false}));process.exitCode=2;}
