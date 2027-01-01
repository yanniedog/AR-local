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
  'cdr_quality_cache.py', 'pi_cdr_quality_activate.py',
  'pi_cdr_quality_activate_checks.py',
  'pi_cdr_quality_local_checkout.py',
  'pi_cdr_quality_local_upgrade.py',
  'pi_cdr_quality_*.py',
  'pi_code_first_publication_hold.py', 'pi_shared_task.py',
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

export const RETAINED_OFFER_BOOTSTRAP_PATHS = Object.freeze([
  '.github/workflows/arm64-pi-upgrade-rehearsal.yml',
  'app_payload_build.py',
  'app_payload_details.py',
  'app_payload_offer_evidence.py',
  'app_payload_offer_journal.py',
  'app_payload_offer_source.py',
  'pi_cdr_quality_activate.py',
  'pi_daily_sync.py',
]);

// Reviewed stable trust-root closure is separate from the tested candidate.
// Do not self-authorize candidate workflow/launcher code. The current actual
// bootstrap is restricted to this exact source map; actual native qualification and deployment remain separate.
export const GENUINE_PI_ADMISSION = Object.freeze({
  enabled: true,
  bootstrapFiles: {
    ".github/workflows/arm64-pi-upgrade-rehearsal.yml": {
      "mode": "100644",
      "prior_blob": "a07974fb7872d334e6b55afc427f589884942a7a",
      "prior_mode": "100644",
      "sha": "b59b5bc1705319ae30c62233e36fcffe8a2a6cab",
      "status": "modified",
      "type": "blob"
    },
    "app_payload_build.py": {
      "mode": "100644",
      "prior_blob": "adab5054ebeecb858bce220f3a0b87bd9122f640",
      "prior_mode": "100644",
      "sha": "4dbf22f07053d9370c9b4883b1142982cf0ee39f",
      "status": "modified",
      "type": "blob"
    },
    "app_payload_details.py": {
      "mode": "100644",
      "prior_blob": "281eec17cc8ccf69e22127a5b17585ce010ae844",
      "prior_mode": "100644",
      "sha": "9276fce74d58e949da886f0fe72531b7110b9acd",
      "status": "modified",
      "type": "blob"
    },
    "app_payload_offer_evidence.py": {
      "mode": "100644",
      "prior_blob": "8738b772d1b91416ea5d737fcab28ae533050384",
      "prior_mode": "100644",
      "sha": "0a7cc529dedbade6e7ff7ffd60cfb80343be5116",
      "status": "modified",
      "type": "blob"
    },
    "app_payload_offer_journal.py": {
      "mode": "100644",
      "prior_blob": null,
      "prior_mode": null,
      "sha": "8f5316804f821c3d31d50f6e4f2ab5dbbfe8bfe7",
      "status": "added",
      "type": "blob"
    },
    "app_payload_offer_source.py": {
      "mode": "100644",
      "prior_blob": "260b8464a43e3b532aece3e9d73df4cd671dc8f5",
      "prior_mode": "100644",
      "sha": "481beccc784189e9ed1fd9218d2adad3ed8bc76d",
      "status": "modified",
      "type": "blob"
    },
    "pi_cdr_quality_activate.py": {
      "mode": "100644",
      "prior_blob": "05e88bf0959610b1bbfdb5bbd61625ae50949bc1",
      "prior_mode": "100644",
      "sha": "23e8889dab6c6c5d1148007c86dfdcdbda3995e1",
      "status": "modified",
      "type": "blob"
    },
    "pi_daily_sync.py": {
      "mode": "100644",
      "prior_blob": "00a5510e04a0e6a662cbd318743a96cec3988838",
      "prior_mode": "100644",
      "sha": "fefeda5d6cdf51c33b0aa04fb61d3cb9b7ee7098",
      "status": "modified",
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
      "sha": "b59b5bc1705319ae30c62233e36fcffe8a2a6cab"
    },
    "ar_local_backup_policy.py": {
      "mode": "100644",
      "type": "blob",
      "sha": "2dacd407522edae302f2cf81b0d8364c1099149b"
    },
    "ar_local_ingest_schedule.py": {
      "mode": "100644",
      "type": "blob",
      "sha": "ddaa1263ef16405e60d09acdf75ad32bccd4e275"
    },
    "ar_local_operation_lock.py": {
      "mode": "100644",
      "type": "blob",
      "sha": "a1bd732a6de8c49860e39c6dfe2c39c0e475037a"
    },
    "ar_local_pi_runtime.py": {
      "mode": "100644",
      "type": "blob",
      "sha": "ed0a48cebfa6fe29aedc64b505db140d614cb7e9"
    },
    "cdr_product_evidence_acceptance.py": {
      "mode": "100644",
      "type": "blob",
      "sha": "b648a43e3689446a168eeaff96cbeee4aef74377"
    },
    "cdr_quality_cache.py": {
      "mode": "100644",
      "type": "blob",
      "sha": "f07778263c5aca01fe38744971c93a9a9a36cb61"
    },
    "genuine_app.py": {
      "mode": "100644",
      "type": "blob",
      "sha": "ccef9c6b9366f0dea9d0951eae9005ecf6264962"
    },
    "genuine_app_github_receipt.py": {
      "mode": "100644",
      "type": "blob",
      "sha": "9a9c3ad611635a2438922672e770a055de270c2d"
    },
    "pi_cdr_quality_activate.py": {
      "mode": "100644",
      "type": "blob",
      "sha": "23e8889dab6c6c5d1148007c86dfdcdbda3995e1"
    },
    "pi_cdr_quality_activate_checks.py": {
      "mode": "100644",
      "type": "blob",
      "sha": "66a25ef9f89f79b7cf0521d8f4af57cd756ac05c"
    },
    "pi_cdr_quality_activate_evidence.py": {
      "mode": "100644",
      "type": "blob",
      "sha": "586af49239f66525fca90f13c4b8fe5b62ffe120"
    },
    "pi_cdr_quality_digest.py": {
      "mode": "100644",
      "type": "blob",
      "sha": "8fc37f4ee3a7f46d47b7d116f5fe570511b6132a"
    },
    "pi_cdr_quality_local_checkout.py": {
      "mode": "100644",
      "type": "blob",
      "sha": "af57772c0055b069913991ef38cfce3455b1e7ca"
    },
    "pi_cdr_quality_local_upgrade.py": {
      "mode": "100644",
      "type": "blob",
      "sha": "39173aadf32df57dbf4309e8714f25f1bc719a45"
    },
    "pi_cdr_quality_read_io.py": {
      "mode": "100644",
      "type": "blob",
      "sha": "a05b3a6a5a4ad4f5e41071031450aac78593e4e7"
    },
    "pi_cdr_quality_resources.py": {
      "mode": "100644",
      "type": "blob",
      "sha": "ddc52c7c561eecfe665723bd66f4fad2a2fb992d"
    },
    "pi_cdr_quality_runtime_state.py": {
      "mode": "100644",
      "type": "blob",
      "sha": "9dba223a157a6bb5a0160ed21e68299088900431"
    },
    "pi_cdr_quality_service.py": {
      "mode": "100644",
      "type": "blob",
      "sha": "fbd3956e208f295fc5ae5389b1f8a35379915641"
    },
    "pi_cdr_quality_smoke.py": {
      "mode": "100644",
      "type": "blob",
      "sha": "192bde2ceee473118f4ab02ec216bb2461e559b9"
    },
    "pi_cdr_quality_window.py": {
      "mode": "100644",
      "type": "blob",
      "sha": "53f8e59455852468f844549bd3a8d801bd9cce25"
    },
    "pi_cdr_recovery.py": {
      "mode": "100644",
      "type": "blob",
      "sha": "b0bb877349126fc525ff24f8c918afbdebda2044"
    },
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
    "pi_deploy_verify.py": {
      "mode": "100644",
      "type": "blob",
      "sha": "5a111c64ad4bbaa270d1f02708c680b3ff644145"
    },
    "tools/pi_upgrade/capture-inventory.py": {
      "mode": "100644",
      "type": "blob",
      "sha": "116644b6c2914443bed7db2a0ef4d754fe7df74c"
    },
    "tools/pi_upgrade/guest-rehearsal.sh": {
      "mode": "100644",
      "type": "blob",
      "sha": "733cf2dc07e3455f9eb2b1f90d8a014e22d08af0"
    },
    "tools/pi_upgrade/native-acquire.sh": {
      "mode": "100644",
      "type": "blob",
      "sha": "33879348b1c0c96bddf93bb568d7fa33fec1571b"
    },
    "tools/pi_upgrade/observe-app-revision.cjs": {
      "mode": "100644",
      "type": "blob",
      "sha": "e8c518a0ce1c517a54e22f74a83fabb50c677a1e"
    },
    "tools/pi_upgrade/pi_upgrade.py": {
      "mode": "100644",
      "type": "blob",
      "sha": "36a28e5d2540db3412cb1aac5d90f8beb88f3549"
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
      "sha": "517590ecec07b50834110c9d25d93bf96d90fb96"
    },
    "tools/pi_upgrade/rehearse-local-checkout.py": {
      "mode": "100644",
      "type": "blob",
      "sha": "a56c1f81e81ff6e5d7ca1b154ab4886b91a15d21"
    },
    "tools/pi_upgrade/retained_source.py": {
      "mode": "100644",
      "type": "blob",
      "sha": "50344811c1b5635df583c5c0e2136af75fed8644"
    },
    "tools/pi_upgrade/sandbox_boundary.py": {
      "mode": "100644",
      "type": "blob",
      "sha": "bcb4a689c8bde79e948d0c34705e542965d12089"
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
// Only these pre-existing ordinary product paths are temporarily included in
// the exact code-first bootstrap. A standalone edit keeps its prior route;
// the controller, hold authority, workflow and closure stay fail-closed.
const CODE_FIRST_ORDINARY_PRODUCT_PATHS = new Set([
  'app_payload_build.py', 'app_payload_observed.py', 'app_payload_public_github.py',
  'app_payload_publish.py', 'app_payload_revisions_github.py', 'app_payload_secure_upload.py',
  'app_payload_v2.py', 'app_payload_v3_github.py', 'pi_payload_daily_archive.py',
  'pi_product_evidence_retry.py', 'pi_publication_retry.py', 'publication_status.py',
]);

// These six exact retained-offer producer paths already have ordinary app-ci
// routing outside the complete reviewed migration. Bootstrap membership alone
// must not turn standalone producer maintenance into a genuine Pi route.
const RETAINED_OFFER_ORDINARY_PRODUCT_PATHS = new Set([
  'app_payload_build.py', 'app_payload_details.py', 'app_payload_offer_evidence.py',
  'app_payload_offer_journal.py', 'app_payload_offer_source.py', 'pi_daily_sync.py',
]);

export function requestsGenuinePiRoute(files) {
  const names=namesOf(files),a=GENUINE_PI_ADMISSION;
  // Exact reviewed retained-offer producer postimages cannot be introduced as
  // an ordinary fragment of the coordinated migration. Other ordinary hashes
  // retain their existing CI route; deleted files have no candidate postimage.
  const retainedOfferFragment=files.some(file=>file&&typeof file==='object'&&
    file.status!=='removed'&&RETAINED_OFFER_ORDINARY_PRODUCT_PATHS.has(file.filename)&&
    typeof file.sha==='string'&&file.sha===a.bootstrapFiles[file.filename]?.sha);
  return requestsGenuinePiBootstrap(files) || retainedOfferFragment || names.some(name=>name!==APP_CI_MIGRATION_PATH &&
    (GENUINE_PI_PATHS.some(pattern=>pathMatches(name,pattern))||a.ordinaryPaths.some(pattern=>pathMatches(name,pattern))||(Object.hasOwn(a.bootstrapFiles,name)&&!CODE_FIRST_ORDINARY_PRODUCT_PATHS.has(name)&&!RETAINED_OFFER_ORDINARY_PRODUCT_PATHS.has(name))||Object.hasOwn(a.closure,name)));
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
  // The exact mixed publication bootstrap requires both the ordinary product
  // regression suite and the genuine ARM native primitive. The ordinary suite
  // is supplemental only; no mock result substitutes for actual native proof.
  // Exact paired trust-root/workflow migration must retain producer tests too.
  if(requestsGenuinePiBootstrap(files) && names.length===2 && names.includes(GENUINE_PI_WORKFLOW.path) &&
      (names.includes('pi_shared_task.py') || names.includes('pi_code_first_publication_hold.py'))) {
    if(!ordinary.some(workflow=>workflow.name==='app-ci'))
      throw new Error('Exact paired migration must trigger ordinary app-ci; no genuine-only fallback');
    return [...ordinary,GENUINE_PI_WORKFLOW];
  }
  // Exact retained-offer migration only: seven source files plus its pinned
  // workflow. Actual producer CI and native ARM evidence both remain mandatory.
  if(requestsGenuinePiBootstrap(files) && names.length===RETAINED_OFFER_BOOTSTRAP_PATHS.length &&
      RETAINED_OFFER_BOOTSTRAP_PATHS.every(path=>names.includes(path))) {
    if(!['app-ci','pr-closeout-ci'].every(name=>ordinary.some(workflow=>workflow.name===name)))
      throw new Error('Exact retained-offer migration must trigger both ordinary producer and closeout CI');
    return [...ordinary,GENUINE_PI_WORKFLOW];
  }
  if(requestsGenuinePiBootstrap(files) && names.includes('pi_code_first_publication_hold.py') && names.some(name=>CODE_FIRST_ORDINARY_PRODUCT_PATHS.has(name)))
    return [...ordinary,GENUINE_PI_WORKFLOW];
  return [...ordinary.filter(w=>w.name!=='app-ci'),GENUINE_PI_WORKFLOW];
}
