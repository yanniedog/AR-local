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
  'pi_ci_access.py', 'pi_ci_activate.py', 'pi_ci_install.py',
  'pi_ci_release.py', 'pi_ci_snapshot.py', 'pi_ci_worker.py', 'pi_ci_resources.py',
  'pi_shared_queue_post_hooks.py', 'pi_cdr_quality_activate_checks.py',
  'genuine_app.py', 'genuine_source_binding.py',
  'tools/pi_upgrade/**',
  '.github/workflows/arm64-pi-upgrade-rehearsal.yml',
];
const APP_CI_MIGRATION_PATH = '.github/workflows/app-ci.yml';
export const GENUINE_PI_WORKFLOW = {
  name: 'ARM64 Pi upgrade rehearsal',
  path: '.github/workflows/arm64-pi-upgrade-rehearsal.yml',
  paths: [...GENUINE_PI_PATHS, APP_CI_MIGRATION_PATH],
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
      "sha": "4822bb443939ca7f44906323eac9fde83b33221a",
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
    "genuine_source_binding.py": {
      "mode": "100644",
      "prior_blob": null,
      "prior_mode": null,
      "sha": "af6b10a46ab4166bce7e96347a974e566f18454d",
      "status": "added",
      "type": "blob"
    },
    "pi_cdr_quality_activate_checks.py": {
      "mode": "100644",
      "prior_blob": "66fee8e2c81f4ba3e913a614429e0822a42e1d8b",
      "prior_mode": "100644",
      "sha": "ddedc115f0f9c7671fcf27bb5a5927d4baa53440",
      "status": "modified",
      "type": "blob"
    },
    "pi_ci_access.py": {
      "mode": "100644",
      "prior_blob": "607becf41d26547c2d8763be65838e9add106d4c",
      "prior_mode": "100644",
      "sha": "5d58c93ea53b2178e256eaf6bde7a4e5233b0d97",
      "status": "modified",
      "type": "blob"
    },
    "pi_ci_activate.py": {
      "mode": "100644",
      "prior_blob": "9f35e0e6ade53665b6692ea9e8e1aee7b1dab060",
      "prior_mode": "100644",
      "sha": "fe18ee02862a6f253f4a768351f7d48c54cb1171",
      "status": "modified",
      "type": "blob"
    },
    "pi_ci_install.py": {
      "mode": "100644",
      "prior_blob": "227b9bd0378f5bd1d606aa40e4fb80ed82698896",
      "prior_mode": "100644",
      "sha": "c5ae4753f7aa9bcf6e9dbd281492dd26640d5190",
      "status": "modified",
      "type": "blob"
    },
    "pi_ci_release.py": {
      "mode": "100644",
      "prior_blob": "544940a4c7da88febf08a673640329b1936303fa",
      "prior_mode": "100644",
      "sha": "fa86d5592f16d2b674bb5984b9ebade1274f3860",
      "status": "modified",
      "type": "blob"
    },
    "pi_ci_snapshot.py": {
      "mode": "100644",
      "prior_blob": "fd4176a20dc0ec445fd22d4757e9b10683774484",
      "prior_mode": "100644",
      "sha": "6ec00bc9f15f4adcc5ff092bfb6d39eab8d97c83",
      "status": "modified",
      "type": "blob"
    },
    "pi_ci_worker.py": {
      "mode": "100644",
      "prior_blob": "c34a448f1be69c72f3c1cc4bb36a90766d72f461",
      "prior_mode": "100644",
      "sha": "12297659eef1e5cf8e1312e20ae103d280bc1813",
      "status": "modified",
      "type": "blob"
    },
    "pi_shared_queue_post_hooks.py": {
      "mode": "100644",
      "prior_blob": "e93014adf8329983afd7c604e3d405292b1dd715",
      "prior_mode": "100644",
      "sha": "c71b436bd13b1764b92bdf4fcbb3643ae0ba3a59",
      "status": "modified",
      "type": "blob"
    },
    "tools/pi_upgrade/README.md": {
      "mode": "100644",
      "prior_blob": null,
      "prior_mode": null,
      "sha": "7fa47c63c2ec7da2dca4d9d4a907b9294b1182a3",
      "status": "added",
      "type": "blob"
    },
    "tools/pi_upgrade/capture-inventory.py": {
      "mode": "100644",
      "prior_blob": null,
      "prior_mode": null,
      "sha": "02e2e0f5375153167243200f53344b731bf6e3b5",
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
      "sha": "cec12ca8135b897e35f64b53f3e8d660798b88b6",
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
      "sha": "5cb8ff8c429cfa72db7f75e1e232e9419970952a",
      "status": "added",
      "type": "blob"
    },
    "tools/pi_upgrade/prepare_release_input.py": {
      "mode": "100644",
      "prior_blob": null,
      "prior_mode": null,
      "sha": "5b75cacbef19ffdb3d734eec919baf721f1d2515",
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
      "sha": "f248266b66f8d7d456b516c345b01f675453586d",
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
    ".github/workflows/arm64-pi-upgrade-rehearsal.yml": {
      "mode": "100644",
      "type": "blob",
      "sha": "4822bb443939ca7f44906323eac9fde83b33221a"
    },
    "genuine_app.py": {
      "mode": "100644",
      "type": "blob",
      "sha": "4c84ee7b2a71f7b7e1ca606a24f8efe4b52d7e93"
    },
    "genuine_source_binding.py": {
      "mode": "100644",
      "type": "blob",
      "sha": "af6b10a46ab4166bce7e96347a974e566f18454d"
    },
    "pi_cdr_quality_activate_checks.py": {
      "mode": "100644",
      "type": "blob",
      "sha": "ddedc115f0f9c7671fcf27bb5a5927d4baa53440"
    },
    "pi_ci_access.py": {
      "mode": "100644",
      "type": "blob",
      "sha": "5d58c93ea53b2178e256eaf6bde7a4e5233b0d97"
    },
    "pi_ci_activate.py": {
      "mode": "100644",
      "type": "blob",
      "sha": "fe18ee02862a6f253f4a768351f7d48c54cb1171"
    },
    "pi_ci_install.py": {
      "mode": "100644",
      "type": "blob",
      "sha": "c5ae4753f7aa9bcf6e9dbd281492dd26640d5190"
    },
    "pi_ci_release.py": {
      "mode": "100644",
      "type": "blob",
      "sha": "fa86d5592f16d2b674bb5984b9ebade1274f3860"
    },
    "pi_ci_resources.py": {
      "mode": "100644",
      "sha": "5f21ab7c238f78a10461e32126399de975ff7b4b",
      "type": "blob"
    },
    "pi_ci_snapshot.py": {
      "mode": "100644",
      "type": "blob",
      "sha": "6ec00bc9f15f4adcc5ff092bfb6d39eab8d97c83"
    },
    "pi_ci_worker.py": {
      "mode": "100644",
      "type": "blob",
      "sha": "12297659eef1e5cf8e1312e20ae103d280bc1813"
    },
    "pi_shared_queue_post_hooks.py": {
      "mode": "100644",
      "type": "blob",
      "sha": "c71b436bd13b1764b92bdf4fcbb3643ae0ba3a59"
    },
    "tools/pi_upgrade/capture-inventory.py": {
      "mode": "100644",
      "type": "blob",
      "sha": "02e2e0f5375153167243200f53344b731bf6e3b5"
    },
    "tools/pi_upgrade/guest-rehearsal.sh": {
      "mode": "100644",
      "type": "blob",
      "sha": "9932efdaf16415024a0cce01cf9d1d624261557a"
    },
    "tools/pi_upgrade/native-acquire.sh": {
      "mode": "100644",
      "type": "blob",
      "sha": "cec12ca8135b897e35f64b53f3e8d660798b88b6"
    },
    "tools/pi_upgrade/observe-app-revision.cjs": {
      "mode": "100644",
      "type": "blob",
      "sha": "e8c518a0ce1c517a54e22f74a83fabb50c677a1e"
    },
    "tools/pi_upgrade/pi_upgrade.py": {
      "mode": "100644",
      "type": "blob",
      "sha": "5cb8ff8c429cfa72db7f75e1e232e9419970952a"
    },
    "tools/pi_upgrade/prepare_release_input.py": {
      "mode": "100644",
      "type": "blob",
      "sha": "5b75cacbef19ffdb3d734eec919baf721f1d2515"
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
      "sha": "f248266b66f8d7d456b516c345b01f675453586d"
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
  requireGenuinePiRoute(files,evidence);
  return [...ordinary.filter(w=>w.name!=='app-ci'),GENUINE_PI_WORKFLOW];
}
