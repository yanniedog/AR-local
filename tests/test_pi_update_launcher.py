from pathlib import Path, PurePosixPath
import subprocess

import pytest

from ar_local_git import (
    _parse_main_ref,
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


def test_real_git_main_response_when_available():
    # A local ls-remote reads actual Git refs; it needs no network in CI.
    output = subprocess.check_output([
        'git', '-C', str(ROOT), 'ls-remote', '.', 'refs/heads/main'
    ], text=True).strip()
    if not output:
        pytest.skip('checkout has no local main branch')
    assert _parse_main_ref(output) == subprocess.check_output([
        'git', '-C', str(ROOT), 'rev-parse', 'refs/heads/main'
    ], text=True).strip()


def test_real_git_head_is_not_a_main_response():
    output = subprocess.check_output([
        'git', '-C', str(ROOT), 'ls-remote', '.', 'HEAD'
    ], text=True).strip()
    with pytest.raises(ValueError):
        _parse_main_ref(output)


def test_launcher_updates_are_classified_as_pi_relevant():
    for path in ('start_here.py', 'ar_local_git.py'):
        assert paths_touch_pi_deploy([path])
