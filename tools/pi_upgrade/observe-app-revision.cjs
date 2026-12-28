'use strict';
// One read-only execution of the shipping reader on two original published
// same-day selections. Inputs are original bytes, not modified fixtures.
const fs = require('node:fs');
const path = require('node:path');
const crypto = require('node:crypto');
const { execFileSync } = require('node:child_process');
const hash = bytes => crypto.createHash('sha256').update(bytes).digest('hex');
function need(value, message) { if (!value) throw Error(message); }
function exactFile(name, cap) {
  need(path.isAbsolute(name) && fs.realpathSync(name) === name, 'noncanonical original');
  const stat = fs.statSync(name);
  need(stat.isFile() && stat.size > 0 && stat.size <= cap, 'original input size invalid');
  return fs.readFileSync(name);
}
const [root, expected, oldManifest, oldIndex, newManifest, newIndex] = process.argv.slice(2);
need(process.argv.length === 8 && /^[a-f0-9]{40}$/.test(expected), 'usage: node observe-app-revision.cjs /app commit /old-manifest /old-index /new-manifest /new-index');
need(path.isAbsolute(root) && fs.realpathSync(root) === root, 'noncanonical source root');
const git = (...args) => execFileSync('git', ['-C', root, ...args], { encoding: 'utf8', timeout: 15000 }).trim();
need(git('rev-parse','--show-toplevel') === root && git('rev-parse','HEAD') === expected
  && !git('status','--porcelain=v1','--untracked-files=normal'), 'exact clean app source required');
const source = path.join(root,'mobile','src');
const ts = require(path.join(root,'mobile','node_modules','typescript'));
require.extensions['.ts'] = (module, filename) => {
  need(filename.startsWith(source + path.sep) && fs.realpathSync(filename) === filename, 'only actual app source allowed');
  module._compile(ts.transpileModule(fs.readFileSync(filename,'utf8'), {
    compilerOptions: {module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2022},fileName:filename,
  }).outputText,filename);
};
const revisionPath = path.join(source,'data','payloadRevision.ts');
const {validateRevisionHead,assertRevisionManifest,assertNoRevisionRollback,samePayloadIdentity} = require(revisionPath);
function readOriginal(manifestPath,indexPath) {
  const mb=exactFile(manifestPath,65536), ib=exactFile(indexPath,4*1024*1024);
  const manifest=JSON.parse(mb), index=JSON.parse(ib);
  need(manifest.repo==='yanniedog/AR-local' && index.revision_protocol===1,'original protocol/repo differs');
  const head=validateRevisionHead(index.revision_heads[manifest.run_date],manifest.run_date,manifest.repo);
  need(head.manifest_sha256===hash(mb),'original manifest not selected by original index');
  assertRevisionManifest(manifest,head,manifest.run_date,manifest.repo);
  return {manifest,head,manifest_sha256:hash(mb),index_sha256:hash(ib)};
}
const old=readOriginal(oldManifest,oldIndex), next=readOriginal(newManifest,newIndex);
need(old.manifest.run_date===next.manifest.run_date && old.head.revision<next.head.revision
  && !samePayloadIdentity(old.manifest,next.manifest),'no actual distinct same-day correction');
assertNoRevisionRollback(old.manifest,next.manifest);
function refusal(action,expectedMessage) {
  try { action(); } catch (e) { need(e.message===expectedMessage,'unexpected actual reader outcome'); return e.message; }
  throw Error('actual reader unexpectedly accepted invalid selection');
}
const result={
  schema:'ar-app-genuine-revision-reader-v1', source_commit:expected, clean_source:true,
  revision_source_sha256:hash(exactFile(revisionPath,1024*1024)),
  old:{manifest_sha256:old.manifest_sha256,index_sha256:old.index_sha256,head:old.head},
  new:{manifest_sha256:next.manifest_sha256,index_sha256:next.index_sha256,head:next.head},
  actual_refusals:{
    stale:refusal(()=>assertNoRevisionRollback(next.manifest,old.manifest),'Selected payload revision is stale; retaining verified data'),
    old_body_new_head:refusal(()=>assertRevisionManifest(old.manifest,next.head,next.manifest.run_date,next.manifest.repo),'Selected payload manifest binding mismatch'),
    new_body_old_head:refusal(()=>assertRevisionManifest(next.manifest,old.head,old.manifest.run_date,old.manifest.repo),'Selected payload manifest binding mismatch')
  }
};
need(git('rev-parse','HEAD')===expected && !git('status','--porcelain=v1','--untracked-files=normal'),'source changed during execution');
process.stdout.write(JSON.stringify(result)+'\n');
