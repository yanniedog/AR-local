/** Deterministic product CI; vendor reviews are deliberately absent. */
export const PRODUCT_CI_WORKFLOWS = [
  {
    name: 'app-ci', path: '.github/workflows/app-ci.yml',
    paths: [
      'app_payload*.py', 'app_sample.py', 'contracts/**', 'cdr_*.py', 'cdr_terms/**',
      'pi_*.py', 'laptop_*.py', 'process_safety.py', 'laptop_*.ps1', 'native/**',
      'install_laptop_backup_task*.ps1', 'install_laptop_backup_dispatcher*.ps1',
      'install_laptop_backup_nonadmin_dispatcher*.ps1', 'install_laptop_backup_trusted_dispatcher*.ps1',
      'run_laptop_backup_task.ps1', 'update_laptop_backup_user_session.ps1',
      'run_laptop_backup_dispatcher.ps1', 'run_laptop_backup_nonadmin_dispatcher.ps1',
      'run_laptop_backup_trusted_child.ps1', 'payload_crypto.py', 'release_transport.py',
      'ar_local_pi_runtime.py', 'ar_local_operation_lock.py', 'verify_local*.py',
      'dashboard/**', 'deploy/pi/**', 'scripts/*.py', 'cdr_domain/**', 'cdr_pipeline/**',
      'cleanup_removed_cdr_sector.py', 'requirements.txt', 'requirements-terms.txt',
      'tests/**', '.github/workflows/app-ci.yml', '.github/workflows/pi-*.yml',
      'scripts/configure_pi_workflow_ssh.sh',
    ],
    jobs: ['process liveness (Windows)', 'payload builder (pytest)', 'dispatcher contract (Windows PowerShell 5.1)'],
  },
  {
    name: 'app-data-service-ci', path: '.github/workflows/app-data-service-ci.yml',
    paths: ['services/app-data/**', 'app_payload_secure_upload.py', '.github/workflows/app-data-service-ci.yml'],
    jobs: ['service-tests'],
  },
  {
    name: 'Firebase functions CI', path: '.github/workflows/firebase-functions-ci.yml',
    paths: ['firebase/functions/**', '.github/workflows/firebase-functions-ci.yml'],
    jobs: ['functions'],
  },
  {
    name: 'historical-candidate-ci', path: '.github/workflows/historical-candidate-ci.yml',
    paths: ['cdr_historical_*.py', 'contracts/historical/**', 'docs/HISTORICAL_CANDIDATE_V1.md',
      'tests/test_cdr_historical_*.py', '.github/workflows/historical-candidate-ci.yml'],
    jobs: ['portable-contract (ubuntu-latest, 3.10)', 'portable-contract (ubuntu-latest, 3.11)',
      'portable-contract (windows-latest, 3.10)', 'portable-contract (windows-latest, 3.11)'],
  },
  {
    name: 'pr-closeout-ci', path: '.github/workflows/pr-closeout-ci.yml',
    paths: ['scripts/**', 'wait_for_bots.mjs', 'package.json', '.github/workflows/**',
      '.github/rulesets/**', '.github/MERGE_POLICY.md', 'WORKFLOW.md', 'AGENTS.md'],
    jobs: ['closeout-contract (ubuntu-latest)', 'closeout-contract (windows-latest)'],
  },
];


/** Genuine Pi upgrade path only. Adoption requires the actual ARM PR workflow
 * and trusted exact-head policy migration; not a fallback for mixed product PRs. */
export const GENUINE_PI_PATHS = [
  'pi_cdr_quality_activate.py',
  'pi_cdr_quality_activate_checks.py',
  'pi_cdr_quality_local_checkout.py',
  'pi_cdr_quality_local_upgrade.py',
  'pi_cdr_quality_*.py',
  'ar_local_backup_policy.py',
  'ar_local_ingest_schedule.py',
  'ar_local_operation_lock.py',
  'ar_local_pi_runtime.py',
  'cdr_product_evidence_acceptance.py',
  'pi_cdr_recovery.py',
  'pi_deploy_verify.py',
  'pi_ci_release.py',
  'pi_ci_resources.py',
  'genuine_app.py',
  'tools/pi_upgrade/**',
  '.github/workflows/arm64-pi-upgrade-rehearsal.yml',
];
const APP_CI_MIGRATION_PATH = '.github/workflows/app-ci.yml';
export const GENUINE_PI_WORKFLOW = {
  name: 'ARM64 Pi upgrade rehearsal',
  path: '.github/workflows/arm64-pi-upgrade-rehearsal.yml',
  // Physical workflow triggers are deliberately narrower than the guarded
  // dependency scope above. Dependency-only paths are NOT admitted: they
  // fail closed in getApplicableProductCi before any app-ci is omitted.
  paths: [
    'pi_cdr_quality_activate.py', 'pi_cdr_quality_activate_checks.py',
    'pi_cdr_quality_local_checkout.py', 'pi_cdr_quality_local_upgrade.py',
    'pi_ci_release.py', 'pi_ci_resources.py', 'genuine_app.py',
    'tools/pi_upgrade/**', '.github/workflows/arm64-pi-upgrade-rehearsal.yml',
    APP_CI_MIGRATION_PATH,
  ],
  jobs: ['genuine-rehearsal'],
};
PRODUCT_CI_WORKFLOWS.push(GENUINE_PI_WORKFLOW);

// Reviewed stable trust-root closure is separate from the tested candidate.
// Do not self-authorize candidate workflow/launcher code. The current actual
// bootstrap is restricted to this exact source map; actual native qualification and deployment remain separate.
export const GENUINE_PI_ADMISSION = Object.freeze({
  enabled: true,
  bootstrapFiles: {
    ".github/workflows/app-ci.yml": {
      "mode": "100644",
      "prior_blob": "a75245aef0e350bc98273f3122aa20484d01c14d",
      "prior_mode": "100644",
      "sha": "154a6670e8de1944a7d01f6a2001bb8c6c459230",
      "status": "modified",
      "type": "blob"
    },
    ".github/workflows/arm64-pi-upgrade-rehearsal.yml": {
      "mode": "100644",
      "prior_blob": null,
      "prior_mode": null,
      "sha": "6fcf4ad4950dd9559d4b260763afd45905c4a68a",
      "status": "added",
      "type": "blob"
    },
    "genuine_app.py": {
      "mode": "100644",
      "prior_blob": null,
      "prior_mode": null,
      "sha": "4c84ee7b2a71f7b7e1ca606a24f8efe4b52d7e93",
      "status": "added",
      "type": "blob"
    },
    "pi_cdr_quality_activate.py": {
      "mode": "100644",
      "prior_blob": "7e1c14dd2e79582fd7d12739bbe450ccc0c665da",
      "prior_mode": "100644",
      "sha": "527bb9f2afea43bf56bda3903f42ff2b9c3ee66d",
      "status": "modified",
      "type": "blob"
    },
    "pi_cdr_quality_activate_checks.py": {
      "mode": "100644",
      "prior_blob": "66fee8e2c81f4ba3e913a614429e0822a42e1d8b",
      "prior_mode": "100644",
      "sha": "66a25ef9f89f79b7cf0521d8f4af57cd756ac05c",
      "status": "modified",
      "type": "blob"
    },
    "pi_cdr_quality_local_checkout.py": {
      "mode": "100644",
      "prior_blob": null,
      "prior_mode": null,
      "sha": "b90bb34cef081244fe00a9d3126832ca13fbde5f",
      "status": "added",
      "type": "blob"
    },
    "pi_cdr_quality_local_upgrade.py": {
      "mode": "100644",
      "prior_blob": null,
      "prior_mode": null,
      "sha": "bd4aacbf7668bddbb2fd3ef8a15c406514048267",
      "status": "added",
      "type": "blob"
    },
    "tools/pi_upgrade/README.md": {
      "mode": "100644",
      "prior_blob": null,
      "prior_mode": null,
      "sha": "1072f8f99b4cb389cbe475abdb81af1a50f12081",
      "status": "added",
      "type": "blob"
    },
    "tools/pi_upgrade/capture-inventory.py": {
      "mode": "100644",
      "prior_blob": null,
      "prior_mode": null,
      "sha": "7a759bfb3a4aaae716d7d5487cf4edff5058020c",
      "status": "added",
      "type": "blob"
    },
    "tools/pi_upgrade/guest-rehearsal.sh": {
      "mode": "100644",
      "prior_blob": null,
      "prior_mode": null,
      "sha": "9932efdaf16415024a0cce01cf9d1d624261557a",
      "status": "added",
      "type": "blob"
    },
    "tools/pi_upgrade/native-acquire.sh": {
      "mode": "100644",
      "prior_blob": null,
      "prior_mode": null,
      "sha": "0eac304c0061a743ed65daf2b82dcd47d1441cc4",
      "status": "added",
      "type": "blob"
    },
    "tools/pi_upgrade/observe-app-revision.cjs": {
      "mode": "100644",
      "prior_blob": null,
      "prior_mode": null,
      "sha": "e8c518a0ce1c517a54e22f74a83fabb50c677a1e",
      "status": "added",
      "type": "blob"
    },
    "tools/pi_upgrade/pi_upgrade.py": {
      "mode": "100644",
      "prior_blob": null,
      "prior_mode": null,
      "sha": "785c01e4597f3ad82e4660455c2be252db5f34e0",
      "status": "added",
      "type": "blob"
    },
    "tools/pi_upgrade/prepare_release_input.py": {
      "mode": "100644",
      "prior_blob": null,
      "prior_mode": null,
      "sha": "38f190e2498fc320321c053bb66619a942b7f747",
      "status": "added",
      "type": "blob"
    },
    "tools/pi_upgrade/public_core.py": {
      "mode": "100644",
      "prior_blob": null,
      "prior_mode": null,
      "sha": "42ca329e9b743d417b2a068246b91a8d1b3ec79e",
      "status": "added",
      "type": "blob"
    },
    "tools/pi_upgrade/rehearsal_service.py": {
      "mode": "100644",
      "prior_blob": null,
      "prior_mode": null,
      "sha": "cb8cba0b79392998237696acd07dc559597eb0d9",
      "status": "added",
      "type": "blob"
    },
    "tools/pi_upgrade/rehearse-arm64.sh": {
      "mode": "100644",
      "prior_blob": null,
      "prior_mode": null,
      "sha": "c934dda615bdd44e06bbdb09bd0e7285bd318593",
      "status": "added",
      "type": "blob"
    },
    "tools/pi_upgrade/rehearse-local-checkout.py": {
      "mode": "100644",
      "prior_blob": null,
      "prior_mode": null,
      "sha": "87db8f4b66773ea57f78d1b18bd258ee161501bd",
      "status": "added",
      "type": "blob"
    },
    "tools/pi_upgrade/retained_source.py": {
      "mode": "100644",
      "prior_blob": null,
      "prior_mode": null,
      "sha": "50344811c1b5635df583c5c0e2136af75fed8644",
      "status": "added",
      "type": "blob"
    },
    "tools/pi_upgrade/sandbox_boundary.py": {
      "mode": "100644",
      "prior_blob": null,
      "prior_mode": null,
      "sha": "94770b765a3c9e1c03ca30dbc2626c1035eca52e",
      "status": "added",
      "type": "blob"
    }
  },
  ordinaryPaths: [], // genuine ordinary source scope not yet admitted
  closure: {
    ".github/workflows/app-ci.yml": {
      "mode": "100644",
      "type": "blob",
      "sha": "154a6670e8de1944a7d01f6a2001bb8c6c459230"
    },
    ".github/workflows/arm64-pi-upgrade-rehearsal.yml": {
      "mode": "100644",
      "type": "blob",
      "sha": "6fcf4ad4950dd9559d4b260763afd45905c4a68a"
    },
    "genuine_app.py": {
      "mode": "100644",
      "type": "blob",
      "sha": "4c84ee7b2a71f7b7e1ca606a24f8efe4b52d7e93"
    },
    "pi_cdr_quality_activate.py": {
      "mode": "100644",
      "type": "blob",
      "sha": "527bb9f2afea43bf56bda3903f42ff2b9c3ee66d"
    },
    "pi_cdr_quality_activate_checks.py": {
      "mode": "100644",
      "type": "blob",
      "sha": "66a25ef9f89f79b7cf0521d8f4af57cd756ac05c"
    },
    "pi_cdr_quality_local_checkout.py": {
      "mode": "100644",
      "type": "blob",
      "sha": "b90bb34cef081244fe00a9d3126832ca13fbde5f"
    },
    "pi_cdr_quality_local_upgrade.py": {
      "mode": "100644",
      "type": "blob",
      "sha": "bd4aacbf7668bddbb2fd3ef8a15c406514048267"
    },
    "ar_local_backup_policy.py": {"mode":"100644","type":"blob","sha":"2dacd407522edae302f2cf81b0d8364c1099149b"},
    "ar_local_ingest_schedule.py": {"mode":"100644","type":"blob","sha":"ddaa1263ef16405e60d09acdf75ad32bccd4e275"},
    "ar_local_operation_lock.py": {"mode":"100644","type":"blob","sha":"a1bd732a6de8c49860e39c6dfe2c39c0e475037a"},
    "ar_local_pi_runtime.py": {"mode":"100644","type":"blob","sha":"ed0a48cebfa6fe29aedc64b505db140d614cb7e9"},
    "cdr_product_evidence_acceptance.py": {"mode":"100644","type":"blob","sha":"b648a43e3689446a168eeaff96cbeee4aef74377"},
    "pi_cdr_quality_activate_evidence.py": {"mode":"100644","type":"blob","sha":"586af49239f66525fca90f13c4b8fe5b62ffe120"},
    "pi_cdr_quality_digest.py": {"mode":"100644","type":"blob","sha":"8fc37f4ee3a7f46d47b7d116f5fe570511b6132a"},
    "pi_cdr_quality_read_io.py": {"mode":"100644","type":"blob","sha":"a05b3a6a5a4ad4f5e41071031450aac78593e4e7"},
    "pi_cdr_quality_resources.py": {"mode":"100644","type":"blob","sha":"ddc52c7c561eecfe665723bd66f4fad2a2fb992d"},
    "pi_cdr_quality_runtime_state.py": {"mode":"100644","type":"blob","sha":"9dba223a157a6bb5a0160ed21e68299088900431"},
    "pi_cdr_quality_service.py": {"mode":"100644","type":"blob","sha":"fbd3956e208f295fc5ae5389b1f8a35379915641"},
    "pi_cdr_quality_smoke.py": {"mode":"100644","type":"blob","sha":"192bde2ceee473118f4ab02ec216bb2461e559b9"},
    "pi_cdr_quality_window.py": {"mode":"100644","type":"blob","sha":"53f8e59455852468f844549bd3a8d801bd9cce25"},
    "pi_cdr_recovery.py": {"mode":"100644","type":"blob","sha":"b0bb877349126fc525ff24f8c918afbdebda2044"},
    "pi_deploy_verify.py": {"mode":"100644","type":"blob","sha":"5a111c64ad4bbaa270d1f02708c680b3ff644145"},
    "pi_ci_release.py": {
      "mode": "100644",
      "sha": "544940a4c7da88febf08a673640329b1936303fa",
      "type": "blob"
    },
    "pi_ci_resources.py": {
      "mode": "100644",
      "sha": "5f21ab7c238f78a10461e32126399de975ff7b4b",
      "type": "blob"
    },
    "tools/pi_upgrade/capture-inventory.py": {
      "mode": "100644",
      "type": "blob",
      "sha": "7a759bfb3a4aaae716d7d5487cf4edff5058020c"
    },
    "tools/pi_upgrade/guest-rehearsal.sh": {
      "mode": "100644",
      "type": "blob",
      "sha": "9932efdaf16415024a0cce01cf9d1d624261557a"
    },
    "tools/pi_upgrade/native-acquire.sh": {
      "mode": "100644",
      "type": "blob",
      "sha": "0eac304c0061a743ed65daf2b82dcd47d1441cc4"
    },
    "tools/pi_upgrade/observe-app-revision.cjs": {
      "mode": "100644",
      "type": "blob",
      "sha": "e8c518a0ce1c517a54e22f74a83fabb50c677a1e"
    },
    "tools/pi_upgrade/pi_upgrade.py": {
      "mode": "100644",
      "type": "blob",
      "sha": "785c01e4597f3ad82e4660455c2be252db5f34e0"
    },
    "tools/pi_upgrade/prepare_release_input.py": {
      "mode": "100644",
      "type": "blob",
      "sha": "38f190e2498fc320321c053bb66619a942b7f747"
    },
    "tools/pi_upgrade/public_core.py": {
      "mode": "100644",
      "type": "blob",
      "sha": "42ca329e9b743d417b2a068246b91a8d1b3ec79e"
    },
    "tools/pi_upgrade/rehearsal_service.py": {
      "mode": "100644",
      "type": "blob",
      "sha": "cb8cba0b79392998237696acd07dc559597eb0d9"
    },
    "tools/pi_upgrade/rehearse-arm64.sh": {
      "mode": "100644",
      "type": "blob",
      "sha": "c934dda615bdd44e06bbdb09bd0e7285bd318593"
    },
    "tools/pi_upgrade/rehearse-local-checkout.py": {
      "mode": "100644",
      "type": "blob",
      "sha": "87db8f4b66773ea57f78d1b18bd258ee161501bd"
    },
    "tools/pi_upgrade/retained_source.py": {
      "mode": "100644",
      "type": "blob",
      "sha": "50344811c1b5635df583c5c0e2136af75fed8644"
    },
    "tools/pi_upgrade/sandbox_boundary.py": {
      "mode": "100644",
      "type": "blob",
      "sha": "94770b765a3c9e1c03ca30dbc2626c1035eca52e"
    }
  },
});

GENUINE_PI_WORKFLOW.paths.push(...GENUINE_PI_ADMISSION.ordinaryPaths);

function namesOf(files) {
  if (!Array.isArray(files)) throw new Error('Changed-file list unavailable');
  return files.flatMap(file => {
    if (typeof file==='string' && file) return [file];
    if (!file || typeof file.filename!=='string' || !file.filename || (file.previous_filename!=null && (typeof file.previous_filename!=='string'||!file.previous_filename))) throw new Error('Invalid changed-file entry');
    return [file.filename,file.previous_filename].filter(Boolean);
  });
}
export function requestsGenuinePiRoute(files) {
  const names=namesOf(files),a=GENUINE_PI_ADMISSION;
  return requestsGenuinePiBootstrap(files) || names.some(name=>name!==APP_CI_MIGRATION_PATH &&
    (GENUINE_PI_PATHS.some(pattern=>pathMatches(name,pattern))||a.ordinaryPaths.some(pattern=>pathMatches(name,pattern))||Object.hasOwn(a.bootstrapFiles,name)||Object.hasOwn(a.closure,name)));
}
export function requestsGenuinePiBootstrap(files) {
  const expected=Object.keys(GENUINE_PI_ADMISSION.bootstrapFiles);
  const names=namesOf(files);
  return expected.length>0 && files.length===expected.length && new Set(names).size===expected.length && names.every(name=>Object.hasOwn(GENUINE_PI_ADMISSION.bootstrapFiles,name));
}
function requireGenuinePiRoute(files,evidence) {
  const a=GENUINE_PI_ADMISSION;
  if(!a.enabled)throw new Error('Genuine Pi route not yet admitted; no legacy mock fallback');
  if(!evidence || evidence.ancestor!==true || !/^[0-9a-f]{40}$/.test(evidence.headSha||'') || !/^[0-9a-f]{40}$/.test(evidence.baseSha||'') || !Array.isArray(evidence.tree))throw new Error('Exact real source ancestry/tree unavailable');
  const entries=new Map();for(const entry of evidence.tree){if(!entry||typeof entry.path!=='string'||entries.has(entry.path))throw new Error('Invalid actual tree inventory');entries.set(entry.path,entry);}
  for(const [path,expected] of Object.entries(a.closure)){
    const actual=entries.get(path);if(!actual||actual.mode!==expected.mode||actual.type!==expected.type||actual.sha!==expected.sha)throw new Error('Trusted orchestration source differs: '+path);
  }
  if(requestsGenuinePiBootstrap(files)) {
    if(!Array.isArray(evidence.baseTree))throw new Error('Exact real bootstrap predecessor tree unavailable');
    const previous=new Map();for(const entry of evidence.baseTree){if(!entry||typeof entry.path!=='string'||previous.has(entry.path))throw new Error('Invalid real bootstrap predecessor tree');previous.set(entry.path,entry);}
    if(!files.every(file=>{
    const expected=a.bootstrapFiles[file?.filename],actual=entries.get(file?.filename);
    const old=previous.get(file?.filename);
    return !!expected && !file.previous_filename && ['added','modified'].includes(expected.status) && file.status===expected.status && file.sha===expected.sha && actual?.type==='blob' && actual.mode===expected.mode && ['100644','100755'].includes(actual.mode) && actual.sha===expected.sha
      && (expected.status==='added' ? !old && expected.prior_blob===null : old?.type==='blob' && old.sha===expected.prior_blob && old.mode===expected.prior_mode);
    }))throw new Error('Real bootstrap exact predecessor/postimage scope differs');
    return;
  }
  // Future ordinary code/data uses the admitted deterministic genuine test
  // scope, not per-release file pins. Trust-root changes need normal review.
  if(!a.ordinaryPaths.length || !files.length || !files.every(file=>{
    if(!file||file.previous_filename||GENUINE_PI_PATHS.some(pattern=>pathMatches(file.filename,pattern))||Object.hasOwn(a.closure,file.filename)||!a.ordinaryPaths.some(pattern=>pathMatches(file.filename,pattern)))return false;
    const actual=entries.get(file.filename);
    return file.status==='removed'?!actual:['added','modified'].includes(file.status)&&actual?.type==='blob'&&['100644','100755'].includes(actual.mode)&&actual.sha===file.sha;
  }))throw new Error('Change outside approved ordinary genuine scope or exact reviewed trust-root migration');
}

/** The policy's supported glob subset is explicit; unsupported syntax fails closed. */
export function pathMatches(file, pattern) {
  if (!/^[A-Za-z0-9_./*\-]+$/.test(pattern)) throw new Error(`Unsupported CI path pattern: ${pattern}`);
  const expression = pattern.split('**').map((part) => part.split('*')
    .map((literal) => literal.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('[^/]*')).join('.*');
  return new RegExp(`^${expression}$`).test(file);
}

export function getApplicableProductCi(files,evidence) {
  const names=namesOf(files);
  const ordinary=PRODUCT_CI_WORKFLOWS.filter(w=>w!==GENUINE_PI_WORKFLOW&&names.some(name=>w.paths.some(pattern=>pathMatches(name,pattern))));
  if(!requestsGenuinePiRoute(files))return ordinary;
  // A dependency-only or mixed change is deliberately blocked unless every
  // changed path is in the exact bootstrap or an admitted ordinary scope.
  // In particular, never silently drop app-ci for unrelated matching files.
  if(!requestsGenuinePiBootstrap(files) && names.some(name=>!GENUINE_PI_ADMISSION.ordinaryPaths.some(pattern=>pathMatches(name,pattern))))
    throw new Error('Mixed or unadmitted genuine Pi scope; no CI fallback');
  requireGenuinePiRoute(files,evidence);
  return [...ordinary.filter(w=>w.name!=='app-ci'),GENUINE_PI_WORKFLOW];
}
