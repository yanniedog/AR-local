import os
from pathlib import Path, PurePosixPath
import subprocess
import sys

import pytest

from ar_local_git import (
    _read_git_identity,
    public_main_commit,
    git_pull_ff_only,
    git_prep_fetch,
    is_pi_runtime_path,
    protected_pi_checkout,
)
from ar_local_platform import HostKind, host_kind
from pi_deploy_cli import paths_touch_pi_deploy

ROOT = Path(__file__).resolve().parents[1]


def test_canonical_pi_runtime_and_sibling_boundary():
    # The canonical production and site locations from CI_PI_ACCESS.md.
    assert is_pi_runtime_path(PurePosixPath('/srv/ar-local'))
    assert is_pi_runtime_path(PurePosixPath('/srv/ar-local/AR-local'))
    assert is_pi_runtime_path(PurePosixPath('/srv/ar-local/australianrates'))
    assert not is_pi_runtime_path(PurePosixPath('/srv/ar-local-other'))


def test_real_checkout_policy():
    # Use the repository that actually contains the test, not a fabricated repo.
    common = subprocess.check_output([
        'git', '-C', str(ROOT), 'rev-parse', '--path-format=absolute', '--git-common-dir'
    ], text=True).strip()
    ordinary = (
        host_kind() != HostKind.RASPBERRY_PI
        and not any(key.upper().startswith("GIT_CONFIG") or key.upper() in {
            "GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_NAMESPACE", "GIT_INDEX_FILE",
            "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES"
        } for key in os.environ)
        and not is_pi_runtime_path(PurePosixPath(ROOT.as_posix()))
        and not is_pi_runtime_path(PurePosixPath(Path(common).resolve().as_posix()))
    )
    assert protected_pi_checkout(ROOT) is not ordinary


def test_unknown_git_identity_refuses_generic_pull():
    # A genuine tracked file is not a repository directory; fail closed before
    # ever trying to run git pull on an unknown identity.
    path = ROOT / 'start_here.py'
    assert path.is_file()
    assert protected_pi_checkout(path)
    ok, message = git_prep_fetch(path)
    assert not ok and "generic fetch refused" in message
    with pytest.raises(SystemExit) as exc:
        git_pull_ff_only(path)
    assert exc.value.code == 1


def test_real_local_identity():
    actual = subprocess.check_output([
        'git', '-C', str(ROOT), 'rev-parse', '--verify', 'HEAD'
    ], text=True).strip()
    assert _read_git_identity(ROOT, 'rev-parse', '--verify', 'HEAD') == actual


def test_real_git_dir_override_refuses_generic_fetch():
    common = subprocess.check_output([
        'git', '-C', str(ROOT), 'rev-parse', '--path-format=absolute', '--git-common-dir'
    ], text=True).strip()
    env = {**os.environ, 'GIT_DIR': common}
    child = subprocess.run([
        sys.executable, '-B', '-c',
        'from pathlib import Path; from ar_local_git import protected_pi_checkout, git_prep_fetch; '
        'p=Path.cwd(); assert protected_pi_checkout(p); '
        'ok,msg=git_prep_fetch(p); assert not ok and "generic fetch refused" in msg'
    ], cwd=ROOT, env=env, check=False)
    assert child.returncode == 0


@pytest.mark.skipif(os.environ.get('AR_LOCAL_LIVE_PUBLIC_MAIN_TEST') != '1',
                    reason='opt-in genuine public GitHub network check')
def test_real_git_url_rewrite_cannot_redirect_protected_status():
    # Deliberately reproduce the old fault with a real local Git ref and
    # process-scoped config only. No changes to any Git config or repository.
    public_git = 'https://github.com/yanniedog/AR-local.git'
    local_repo = ROOT.as_uri()
    baseline = public_main_commit()
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith('GIT_')}
    env.update(GIT_CONFIG_COUNT='1',
               GIT_CONFIG_KEY_0=f'url.{local_repo}.insteadOf',
               GIT_CONFIG_VALUE_0=public_git)
    local_ref = subprocess.check_output([
        'git', '-C', str(ROOT), 'ls-remote', '.', 'refs/heads/main'
    ], env=env, text=True).strip()
    if not local_ref or local_ref.split()[0] == baseline:
        pytest.skip('no differing genuine local main ref to demonstrate rewrite')
    rewritten = subprocess.check_output([
        'git', '-C', str(ROOT), 'ls-remote', public_git, 'refs/heads/main'
    ], env=env, text=True).strip()
    assert rewritten == local_ref
    actual = subprocess.check_output([
        sys.executable, '-B', '-c',
        'from ar_local_git import public_main_commit; print(public_main_commit())'
    ], cwd=ROOT, env=env, text=True).strip()
    assert actual == baseline != rewritten.split()[0]


def test_launcher_updates_are_classified_as_pi_relevant():
    for path in ('start_here.py', 'ar_local_git.py'):
        assert paths_touch_pi_deploy([path])
